import json
import os
import queue
import signal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import threading
import sys
import unittest
from unittest.mock import Mock, patch

import agent_manager
from agent_manager import AgentManager
from agent_orchestrator import MCPToolOrchestrator
from langchain_chat_agent import LangChainChatAgent
from mcp_agent_client import MCPAgentClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage


def model_response(text):
    return SimpleNamespace(content=text)


class FakeChatAgent:
    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts = []
        self.clear_count = 0

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return model_response(self.responses.pop(0))

    def clear_memory(self):
        self.clear_count += 1


class RecordingChatModel:
    def __init__(self):
        self.calls = []

    def invoke(self, messages):
        self.calls.append(messages)
        return AIMessage(content="reply")


class LangChainChatAgentTests(unittest.TestCase):
    def test_preserves_bounded_history_and_clears_turns(self):
        model = RecordingChatModel()
        agent = LangChainChatAgent(model, "system instructions", message_window_size=4)

        agent.invoke("first request")
        agent.add_message(AIMessage(content="language context"))
        agent.invoke("second request")

        self.assertIsInstance(model.calls[0][0], SystemMessage)
        self.assertEqual(
            [message.content for message in model.calls[1]],
            ["system instructions", "first request", "reply", "language context", "second request"],
        )
        self.assertLessEqual(len(agent._history), 4)

        agent.clear_memory()
        agent.invoke("after reset")
        self.assertEqual(
            [message.content for message in model.calls[2]],
            ["system instructions", "after reset"],
        )


class AgentManagerWakeupTests(unittest.TestCase):
    def make_usb_device(self, action="add", path="/sys/devices/usb1/1-1",
                        product="reSpeaker XVF3800 4-Mic Array",
                        model="", device_type="usb_device"):
        return SimpleNamespace(
            action=action, sys_path=path, device_type=device_type,
            properties={"ID_MODEL": model},
            attributes=Mock(asstring=Mock(return_value=product)),
        )

    def test_usb_detection_matches_respeaker_product_descriptor(self):
        manager = AgentManager.__new__(AgentManager)
        self.assertTrue(manager._AgentManager__is_respeaker_usb_device(self.make_usb_device()))
        self.assertFalse(manager._AgentManager__is_respeaker_usb_device(
            self.make_usb_device(product="USB Keyboard"),
        ))
        self.assertFalse(manager._AgentManager__is_respeaker_usb_device(
            self.make_usb_device(device_type="usb_interface"),
        ))
        device = self.make_usb_device(model="reSpeaker_XVF3800_4-Mic_Array")
        self.assertTrue(manager._AgentManager__is_respeaker_usb_device(device))
        device.attributes.asstring.assert_not_called()

    def test_usb_monitor_subscribes_before_initial_enumeration(self):
        manager = AgentManager.__new__(AgentManager)
        context = Mock()
        monitor = Mock()
        device = self.make_usb_device()
        operations = Mock()
        operations.attach_mock(monitor.start, "subscribe")
        operations.attach_mock(context.list_devices, "enumerate")
        context.list_devices.return_value = [device, self.make_usb_device(product="Keyboard")]
        pyudev = SimpleNamespace(
            Context=Mock(return_value=context),
            Monitor=SimpleNamespace(from_netlink=Mock(return_value=monitor)),
        )
        with patch.dict(sys.modules, {"pyudev": pyudev}):
            manager._AgentManager__initialize_usb_monitor()
        monitor.filter_by.assert_called_once_with(subsystem="usb", device_type="usb_device")
        self.assertEqual([call[0] for call in operations.mock_calls], ["subscribe", "enumerate"])
        self.assertEqual(manager._AgentManager__respeaker_usb_paths, {device.sys_path})

    def test_usb_remove_uses_tracked_path_without_reading_missing_attributes(self):
        manager = self.make_manager()
        device = self.make_usb_device(action="remove")
        manager._AgentManager__respeaker_usb_paths = {device.sys_path}
        manager._AgentManager__audio_device_connected = True
        manager._AgentManager__handle_usb_event(device)
        self.assertFalse(manager._AgentManager__audio_device_connected)
        self.assertEqual(manager._AgentManager__respeaker_usb_paths, set())
        device.attributes.asstring.assert_not_called()

    def test_usb_unrelated_and_duplicate_events_do_not_reset_audio(self):
        manager = self.make_manager()
        device = self.make_usb_device()
        manager._AgentManager__respeaker_usb_paths = {device.sys_path}
        manager._AgentManager__audio_device_connected = True
        for event in (
            device,
            self.make_usb_device(action="remove", path="/sys/devices/usb1/1-2"),
            self.make_usb_device(action="add", path="/sys/devices/usb1/1-2", product="Keyboard"),
            self.make_usb_device(action="change"),
            self.make_usb_device(device_type="usb_interface", path=device.sys_path + ":1.0"),
        ):
            manager._AgentManager__handle_usb_event(event)
        self.assertTrue(manager._AgentManager__audio_device_connected)
        self.assertEqual(manager._AgentManager__respeaker_usb_paths, {device.sys_path})

    def test_usb_monitor_catches_fast_remove_add_and_retries_audio_readiness(self):
        manager = self.make_manager()
        device = self.make_usb_device()
        manager._AgentManager__respeaker_usb_paths = {device.sys_path}
        manager._AgentManager__audio_device_connected = True
        manager._AgentManager__usb_monitor = Mock()
        manager._AgentManager__usb_monitor.poll.side_effect = [
            self.make_usb_device(action="remove"), device, None, None,
        ]

        def recovered():
            manager._AgentManager__audio_device_connected = True
            manager._AgentManager__stop_event.set()

        attempts = []

        def recover():
            attempts.append(True)
            if len(attempts) == 1:
                raise OSError("ALSA card not ready")
            recovered()

        manager._AgentManager__reinitialize_audio = Mock(side_effect=recover)
        with patch.object(manager._AgentManager__stop_event, "wait", return_value=False):
            with patch.object(agent_manager.AgentLogger, "error") as log_error:
                manager._AgentManager__monitor_audio_device()
        manager._AgentManager__reinitialize_audio.assert_called()
        self.assertEqual(manager._AgentManager__reinitialize_audio.call_count, 2)
        log_error.assert_called_once()

    def test_usb_monitor_does_not_recover_after_shutdown(self):
        manager = self.make_manager()
        manager._AgentManager__respeaker_usb_paths = {"/sys/devices/usb1/1-1"}
        manager._AgentManager__audio_device_connected = False
        manager._AgentManager__usb_monitor = Mock()
        manager._AgentManager__usb_monitor.poll.side_effect = (
            lambda timeout: manager._AgentManager__stop_event.set()
        )
        manager._AgentManager__reinitialize_audio = Mock()
        manager._AgentManager__monitor_audio_device()
        manager._AgentManager__reinitialize_audio.assert_not_called()

    def test_audio_reconnect_replaces_pyaudio_playback_and_recording(self):
        manager = self.make_manager("Listening")
        old_pa = Mock()
        new_pa = Mock()
        new_pa.get_device_count.return_value = 1
        new_pa.get_device_info_by_index.return_value = {
            "name": "ReSpeaker 4 Mic Array (UAC1.0)",
        }
        new_play = Mock()
        new_record = Mock()
        old_play = manager._AgentManager__audio_play
        old_record = manager._AgentManager__audio_record
        manager._AgentManager__pa = old_pa
        manager._AgentManager__audio_device_connected = False
        manager._AgentManager__audio_play_queue = Mock()
        manager._AgentManager__audio_record_queue = Mock()
        old_record.stop = Mock()
        old_play.close = Mock()
        manager._AgentManager__wakeup_obj = Mock()
        manager._AgentManager__wakeup_by_button = True
        manager._AgentManager__PyAudio = Mock(return_value=new_pa)
        manager._AgentManager__AudioPlay = Mock(return_value=new_play)
        manager._AgentManager__AudioRecord = Mock(return_value=new_record)
        manager._AgentManager__text2speak.deactivate = Mock()
        manager._AgentManager__text2speak.set_audio_play_handle = Mock()
        manager._AgentManager__text2speak.activate = Mock()

        manager._AgentManager__reinitialize_audio()

        old_pa.terminate.assert_called_once()
        manager._AgentManager__PyAudio.assert_called_once()
        old_record.stop.assert_called_once()
        old_play.close.assert_called_once()
        new_record.start.assert_called_once()
        new_record.activate.assert_called_once()
        manager._AgentManager__text2speak.set_audio_play_handle.assert_called_once_with(new_play)
        self.assertIs(manager._AgentManager__pa, new_pa)
        self.assertIs(manager._AgentManager__audio_play, new_play)
        self.assertIs(manager._AgentManager__audio_record, new_record)

    def test_confirmation_is_only_queued_after_entering_speaking(self):
        manager = self.make_manager("Processing")
        manager._AgentManager__recent_dialogue = []
        manager._AgentManager__text2speach_queue = Mock()
        manager._AgentManager__utils.prepare_text_for_tts.side_effect = lambda text: text
        confirmation = "I'll remind you to have a bath in three minutes."
        states_when_queued = []
        manager._AgentManager__text2speach_queue.put.side_effect = (
            lambda text: states_when_queued.append(manager.state)
        )
        manager._AgentManager__speak_response(confirmation)
        self.assertEqual(states_when_queued, ["Speaking"])
        manager._AgentManager__text2speach_queue.put.assert_called_once_with(confirmation)
        self.assertTrue(manager._AgentManager__is_last_session_end)

    def test_reminder_chime_finishes_before_reminder_is_queued(self):
        manager = self.make_manager()
        manager._AgentManager__notification_stop = threading.Event()
        manager._AgentManager__notification_lock = threading.Lock()
        manager._AgentManager__notification_ids_queued = set()
        manager._AgentManager__notification_ack_queue = queue.Queue()
        manager._AgentManager__mcp_client = Mock()
        manager._AgentManager__mcp_client.call_tool.return_value = {
            "ok": True,
            "result": {"items": [{
                "notification_id": "notification-1", "reminder_content": "Take medicine",
            }]},
        }
        manager._AgentManager__SpeechRequest = lambda text, **kwargs: text
        manager._AgentManager__text2speach_queue = Mock()
        events = []
        manager._AgentManager__audio_play.play_wav_with_priority.side_effect = (
            lambda path, **kwargs: events.append(("chime", path, kwargs))
        )
        manager._AgentManager__text2speach_queue.put.side_effect = (
            lambda text: events.append(("reminder", text))
        )

        def finish_after_poll(interval):
            if events:
                manager._AgentManager__notification_stop.set()
                return True
            return False

        with patch.object(agent_manager.CM, "get", side_effect=lambda key, default=None: {
            "mcp.reminder_poll_interval_seconds": 0.01,
            "raw_voice.file_path": "raw_audio",
            "reminder_audio.attention_chime": "station_chime.wav",
        }.get(key, default)):
            with patch.object(manager._AgentManager__notification_stop, "wait",
                              side_effect=finish_after_poll):
                manager._AgentManager__poll_reminders()

        self.assertEqual(events, [
            ("chime", os.path.join("raw_audio", "station_chime.wav"),
             {"wait": True, "notify_empty": False}),
            ("reminder", "Take medicine"),
        ])

    def test_reminder_is_not_queued_when_chime_playback_fails(self):
        manager = self.make_manager()
        manager._AgentManager__notification_stop = threading.Event()
        manager._AgentManager__notification_lock = threading.Lock()
        manager._AgentManager__notification_ids_queued = set()
        manager._AgentManager__notification_ack_queue = queue.Queue()
        manager._AgentManager__mcp_client = Mock()
        manager._AgentManager__mcp_client.call_tool.return_value = {
            "ok": True,
            "result": {"items": [{
                "notification_id": "notification-1", "reminder_content": "Take medicine",
            }]},
        }
        manager._AgentManager__SpeechRequest = lambda text, **kwargs: text
        manager._AgentManager__text2speach_queue = Mock()
        manager._AgentManager__audio_play.play_wav_with_priority.side_effect = OSError(
            "audio device unavailable",
        )

        polls = []

        def stop_after_poll(interval):
            if polls:
                manager._AgentManager__notification_stop.set()
                return True
            polls.append(True)
            return False

        with patch.object(agent_manager.CM, "get", side_effect=lambda key, default=None: {
            "mcp.reminder_poll_interval_seconds": 0.01,
            "raw_voice.file_path": "raw_audio",
            "reminder_audio.attention_chime": "station_chime.wav",
        }.get(key, default)):
            with patch.object(manager._AgentManager__notification_stop, "wait",
                              side_effect=stop_after_poll):
                with patch.object(agent_manager.AgentLogger, "error") as log_error:
                    manager._AgentManager__poll_reminders()

        manager._AgentManager__text2speach_queue.put.assert_not_called()
        self.assertEqual(manager._AgentManager__notification_ids_queued, set())
        log_error.assert_called_once()

    def test_empty_transcription_resumes_listening_without_prompt_or_reset(self):
        manager = self.make_manager("Listening")
        manager._AgentManager__speech_to_text_empty_callback()
        manager.start_listening.assert_called_once()
        manager._AgentManager__audio_record.activate.assert_called_once()
        manager._AgentManager__utils.play_wav.assert_not_called()
        manager.reset.assert_not_called()
        self.assertEqual(manager.state, "Listening")

    def test_empty_transcription_does_not_interrupt_other_states_or_shutdown(self):
        for state in ("Idle", "Speaking", "Processing"):
            manager = self.make_manager(state)
            manager._AgentManager__speech_to_text_empty_callback()
            manager.start_listening.assert_not_called()
            manager.reset.assert_not_called()
        manager = self.make_manager("Listening")
        manager._AgentManager__stop_event.set()
        manager._AgentManager__speech_to_text_empty_callback()
        manager.start_listening.assert_not_called()

    def make_manager(self, state="Idle"):
        manager = AgentManager.__new__(AgentManager)
        manager.state = state
        manager._AgentManager__wakeup_lock = threading.Lock()
        manager._AgentManager__stop_event = threading.Event()
        manager._AgentManager__audio_record = Mock()
        manager._AgentManager__text2speak = Mock()
        manager._AgentManager__audio_play = Mock()
        manager._AgentManager__utils = Mock()
        manager._AgentManager__is_last_session_end = True
        manager._AgentManager__timer = None
        timer_patch = patch.object(agent_manager.threading, "Timer")
        manager.timer_factory = timer_patch.start()
        self.addCleanup(timer_patch.stop)
        manager.timer_factory.side_effect = lambda *args, **kwargs: Mock()
        manager._AgentManager__machine = agent_manager.Machine(
            model=manager, states=manager._AgentManager__states,
            transitions=manager._AgentManager__transitions, initial=state,
        )
        manager.wake_up = Mock(wraps=manager.wake_up)
        manager.start_listening = Mock(wraps=manager.start_listening)
        manager.reset = Mock(wraps=manager.reset)
        return manager

    def test_listening_timeout_is_ten_seconds_and_empty_input_does_not_extend_it(self):
        manager = self.make_manager("Idle")
        manager.start_listening()
        timer = manager._AgentManager__timer
        self.assertEqual(manager.timer_factory.call_args.args[0], 10)
        timer.start.assert_called_once()
        manager._AgentManager__speech_to_text_empty_callback()
        manager._AgentManager__no_voice_detect_callback(100)
        self.assertIs(manager._AgentManager__timer, timer)
        manager.timer_factory.assert_called_once()
        with patch.object(agent_manager.CM, "get", return_value="raw_audio"):
            manager.timer_factory.call_args.args[1]()
        self.assertEqual(manager.state, "Idle")
        timer.cancel.assert_called_once()
        manager._AgentManager__audio_record.deactivate.assert_called_once()
        manager._AgentManager__audio_play.play_wav_with_priority.assert_called_once_with(
            "raw_audio/system_reset.wav", notify_empty=False,
        )

    def test_valid_command_cancels_listening_timer_and_stale_callback_does_nothing(self):
        manager = self.make_manager("Idle")
        manager.start_listening()
        old_timer = manager._AgentManager__timer
        callback = manager.timer_factory.call_args.args[1]
        with patch.object(agent_manager.CM, "get", return_value="raw_audio"):
            manager.process()
        old_timer.cancel.assert_called_once()
        callback()
        self.assertEqual(manager.state, "Processing")
        manager._AgentManager__audio_play.play_wav_with_priority.assert_not_called()

    def test_returning_from_processing_starts_a_new_ten_second_deadline(self):
        manager = self.make_manager("Idle")
        manager.start_listening()
        with patch.object(agent_manager.CM, "get", return_value="raw_audio"):
            manager.process()
        processing_timer = manager._AgentManager__timer
        manager.start_listening()
        processing_timer.cancel.assert_called_once()
        self.assertEqual(manager.timer_factory.call_args.args[0], 10)
        self.assertIsNot(manager._AgentManager__timer, processing_timer)

    def test_listening_timer_cannot_reset_speaking_or_shutdown(self):
        manager = self.make_manager("Idle")
        manager.start_listening()
        callback = manager.timer_factory.call_args.args[1]
        manager.start_speaking()
        callback()
        self.assertEqual(manager.state, "Speaking")
        manager._AgentManager__audio_play.play_wav_with_priority.assert_not_called()
        manager = self.make_manager("Idle")
        manager.start_listening()
        callback = manager.timer_factory.call_args.args[1]
        manager._AgentManager__stop_event.set()
        callback()
        self.assertEqual(manager.state, "Listening")
        manager._AgentManager__audio_play.play_wav_with_priority.assert_not_called()

    def test_wakeup_waits_for_prompt_and_reactivates_recording(self):
        for state in ("Idle", "Listening", "Speaking", "Processing"):
            with self.subTest(state=state):
                manager = self.make_manager(state)
                events = []
                recorder = manager._AgentManager__audio_record
                recorder.deactivate.side_effect = lambda: events.append("recording off")
                recorder.activate.side_effect = lambda: events.append("recording on")

                def play_prompt(*args, **kwargs):
                    self.assertTrue(kwargs["wait"])
                    self.assertFalse(kwargs["notify_empty"])
                    recorder.activate.assert_not_called()
                    manager._AgentManager__play_empty_callback()
                    manager.start_listening.assert_not_called()
                    manager._AgentManager__wakeup_check()
                    events.append("prompt finished")

                manager._AgentManager__audio_play.play_wav_with_priority.side_effect = play_prompt
                with patch.object(agent_manager.CM, "get", return_value="raw_audio"):
                    manager._AgentManager__wakeup_check()
                self.assertEqual(events, ["recording off", "prompt finished", "recording on"])
                manager.wake_up.assert_called_once()
                self.assertEqual(manager.state, "Listening")
                manager._AgentManager__audio_play.play_wav_with_priority.assert_called_once()
                manager.reset.assert_not_called()

    def test_prompt_failure_does_not_start_listening(self):
        manager = self.make_manager()
        manager._AgentManager__audio_play.play_wav_with_priority.side_effect = OSError("device unavailable")
        with patch.object(agent_manager.CM, "get", return_value="raw_audio"):
            with patch.object(agent_manager.AgentLogger, "error") as log:
                manager._AgentManager__wakeup_check()
        manager.wake_up.assert_not_called()
        manager._AgentManager__audio_record.activate.assert_not_called()
        manager.reset.assert_called_once()
        self.assertEqual(manager.state, "Idle")
        log.assert_called_once()
        self.assertTrue(manager._AgentManager__wakeup_lock.acquire(blocking=False))
        manager._AgentManager__wakeup_lock.release()


class AgentManagerShutdownTests(unittest.TestCase):
    def test_sigterm_stops_and_closes_manager_and_restores_handler(self):
        manager = Mock()
        manager.start.side_effect = lambda: signal.raise_signal(signal.SIGTERM)
        previous = signal.getsignal(signal.SIGTERM)

        with patch.object(agent_manager, "AgentManager", return_value=manager):
            agent_manager.main()

        manager.stop.assert_called_once_with()
        manager.close.assert_called_once_with()
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)

    def test_stop_unblocks_idle_message_loop(self):
        manager = AgentManager.__new__(AgentManager)
        manager._AgentManager__stop_event = threading.Event()
        manager._AgentManager__notification_stop = threading.Event()
        manager._AgentManager__speach2text_queue = queue.Queue()
        manager._AgentManager__notification_ack_queue = queue.Queue()
        worker = threading.Thread(target=manager._AgentManager__process_mcp_messages)

        worker.start()
        manager.stop()
        worker.join(timeout=1.0)

        self.assertFalse(worker.is_alive())
        self.assertTrue(manager._AgentManager__notification_stop.is_set())

    def test_ctrl_c_in_main_closes_manager(self):
        closed = []

        class InterruptingManager:
            def start(self):
                raise KeyboardInterrupt

            def close(self):
                closed.append(True)

        with patch.object(agent_manager, "AgentManager", InterruptingManager):
            agent_manager.main()

        self.assertEqual(closed, [True])


class FakeMCPClient:
    def __init__(self):
        self.calls = []

    def list_tools(self):
        return [{"server": "memories", "name": "search_memories", "description": "Search saved memories."}]

    def call_tool(self, server, tool, arguments):
        self.calls.append((server, tool, arguments))
        return {"ok": True, "result": {"items": [{"summary": "Passport expires in June"}]}}


class MCPToolOrchestratorTests(unittest.TestCase):
    def test_created_reminder_is_confirmed_without_repeating_creation(self):
        class ReminderClient:
            def __init__(self):
                self.calls = []

            def list_tools(self):
                return [{"server": "reminders", "name": "create_reminder"}]

            def call_tool(self, server, tool, arguments):
                self.calls.append((server, tool, arguments))
                return {"ok": True, "result": {
                    "id": "saved-reminder", "reminder_content": "Have a bath",
                    "reminder_type": "one-shot", "date_time": "2026-11-02T21:04:00+08:00",
                }}

        model = FakeChatAgent([
            json.dumps({"action": "call_tools", "tool_calls": [{
                "server": "reminders", "tool": "create_reminder",
                "arguments": {"reminder": {"reminder_content": "Have a bath",
                    "reminder_type": "one-shot", "date_time": "2026-11-02T21:04:00+08:00"}},
            }]}),
            json.dumps({"response_to_user": "I'll remind you to have a bath in three minutes."}),
        ])
        client = ReminderClient()
        result = MCPToolOrchestrator(model, client).process_message(
            "Remind me to have a bath after 3 min", [],
        )
        self.assertEqual(len(client.calls), 1)
        self.assertIn("bath", result["response"])
        self.assertIn("immediately confirm", model.prompts[1])

    def test_failed_plan_retries_tool_planning_instead_of_speaking_preparation(self):
        call = {"server": "memories", "tool": "search_memories", "arguments": {"query": "passport"}}
        model = FakeChatAgent([
            '{"action": "call_tools", "tool_calls": [',
            json.dumps({"action": "call_tools", "tool_calls": [call]}),
            json.dumps({"response_to_user": "Your passport expires in June."}),
        ])
        client = FakeMCPClient()
        result = MCPToolOrchestrator(model, client).process_message("Find my passport information", [])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(result["response"], "Your passport expires in June.")
        self.assertIn("No actions from the rejected output have been executed", model.prompts[1])

    def test_reasoning_tags_do_not_hide_valid_action_json(self):
        call = {"server": "memories", "tool": "search_memories", "arguments": {"query": "passport"}}
        model = FakeChatAgent([
            '<think>I could use {"example": 1}, but need the real tool.</think>\n'
            + json.dumps({"action": "call_tools", "tool_calls": [call]}),
            json.dumps({"response_to_user": "Your passport expires in June."}),
        ])
        client = FakeMCPClient()
        result = MCPToolOrchestrator(model, client).process_message("Find my passport information", [])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(len(model.prompts), 2)
        self.assertIn("June", result["response"])

    def test_failed_plan_retry_explicitly_reports_no_task_started(self):
        model = FakeChatAgent(['{"action":', 'Still preparing your photos'])
        client = FakeMCPClient()
        result = MCPToolOrchestrator(model, client).process_message("Cast photos", [])
        self.assertEqual(client.calls, [])
        self.assertIn("No further action was started", result["response"])

    def test_empty_commands_are_ignored_without_model_or_tool_calls(self):
        for message in ("", " ", "\n\t", None):
            with self.subTest(message=message):
                model = FakeChatAgent([])
                client = Mock()
                result = MCPToolOrchestrator(model, client).process_message(message, [])
                self.assertEqual(result, {"action": "ignore", "response": ""})
                self.assertEqual(model.prompts, [])
                self.assertEqual(model.clear_count, 0)
                self.assertEqual(client.mock_calls, [])

    def test_casting_uses_search_and_discovery_results_in_a_later_tool_round(self):
        ids = [f"photo-{number}" for number in range(10)]

        class NasClient:
            def __init__(self):
                self.calls = []

            def list_tools(self):
                return [{"server": "nas_dlna", "name": name} for name in (
                    "get_media_context", "search_media", "discover_tvs", "cast_media",
                )]

            def call_tool(self, server, tool, arguments):
                self.calls.append((tool, arguments))
                if tool == "get_media_context":
                    result = {"index_ready": True}
                elif tool == "search_media":
                    result = {"total": 10, "items": [{"id": item} for item in ids]}
                elif tool == "discover_tvs":
                    result = {"items": [{"tv_id": "tv-1", "name": "Living room"}]}
                else:
                    self_test.assertEqual(arguments, {
                        "tv_id": "tv-1", "media_ids": ids, "slide_seconds": 10,
                    })
                    result = {"state": "playing", "count": 10}
                return {"ok": True, "result": result}

        self_test = self
        model = FakeChatAgent([
            json.dumps({"action": "call_tools", "tool_calls": [
                {"server": "nas_dlna", "tool": "get_media_context", "arguments": {}},
            ]}),
            json.dumps({"action": "call_tools", "tool_calls": [
                {"server": "nas_dlna", "tool": "search_media",
                 "arguments": {"directory_prefix": "黄山", "media_type": "image", "limit": 10}},
                {"server": "nas_dlna", "tool": "discover_tvs", "arguments": {}},
            ]}),
            json.dumps({"action": "call_tools", "tool_calls": [
                {"server": "nas_dlna", "tool": "cast_media",
                 "arguments": {"tv_id": "tv-1", "media_ids": ids, "slide_seconds": 10}},
            ]}),
            json.dumps({"response_to_user": "The TV accepted your ten-photo slideshow."}),
        ])
        client = NasClient()
        result = MCPToolOrchestrator(model, client).process_message(
            "Please cast top 10 photos onto TV about HuangShan", [],
        )
        self.assertEqual([tool for tool, args in client.calls],
                         ["get_media_context", "search_media", "discover_tvs", "cast_media"])
        self.assertIn("photo-9", model.prompts[2])
        self.assertIn("tv-1", model.prompts[2])
        self.assertIn("黄山", model.prompts[0])
        self.assertIn("accepted", result["response"])

    def test_tool_rounds_are_bounded_and_limit_summary_does_not_execute_more_calls(self):
        call = {"server": "memories", "tool": "search_memories", "arguments": {"query": "passport"}}
        model = FakeChatAgent(
            [json.dumps({"action": "call_tools", "tool_calls": [call]})] * 9
            + [json.dumps({"response_to_user": "I found the information but could not finish the next step."})]
        )
        client = FakeMCPClient()
        result = MCPToolOrchestrator(model, client).process_message("Find it", [])
        self.assertEqual(len(client.calls), 8)
        self.assertIn("could not finish", result["response"])

    def test_raw_tool_json_is_rephrased_instead_of_spoken(self):
        model = FakeChatAgent([
            json.dumps({"action": "call_tools", "tool_calls": [{
                "server": "memories", "tool": "search_memories", "arguments": {"query": "passport"},
            }]}),
            '{"items": [{"summary": "Passport expires in June"}]}',
            json.dumps({"response_to_user": "Your passport expires in June."}),
        ])
        result = MCPToolOrchestrator(model, FakeMCPClient()).process_message("When does it expire?", [])
        self.assertEqual(result["response"], "Your passport expires in June.")
        self.assertEqual(len(model.prompts), 3)

    def test_invalid_spoken_content_gets_one_repair_without_repeating_tools(self):
        invalid_answers = [
            {"ok": True, "result": {"count": 5}},
            ["refresh_status", "running"],
            'Refresh started: {"refresh_status": "running"}',
            '```json\n{"refresh_status": "running"}\n```',
            '<\uFF5C\uFF5CDSML\uFF5C\uFF5C calls><\uFF5C\uFF5CDSML\uFF5C\uFF5C invoke name="talk" string="search_web">',
            'Traceback (most recent call last):\nValueError: NAS unavailable',
            "refresh_status=running; indexed_count=5",
            "Call refresh_media_index to update.",
        ]
        for answer in invalid_answers:
            with self.subTest(answer=answer):
                model = FakeChatAgent([
                    json.dumps({"action": "respond", "response_to_user": answer,
                                "continue_conversation": True}),
                    json.dumps({"response_to_user": "Your photos are being updated. What would you like to see?",
                                "continue_conversation": True}),
                ])
                client = FakeMCPClient()
                result = MCPToolOrchestrator(model, client).process_message("Update my photos", [])
                self.assertEqual(result["response"],
                                 "Your photos are being updated. What would you like to see?")
                self.assertTrue(result["continue_conversation"])
                self.assertEqual(client.calls, [])

    def test_dsml_tool_call_output_is_rejected_during_planning(self):
        model = FakeChatAgent([
            '<\uFF5C\uFF5CDSML\uFF5C\uFF5C calls><\uFF5C\uFF5CDSML\uFF5C\uFF5C invoke name="talk" string="search_web">',
            json.dumps({
                "action": "respond",
                "response_to_user": "I couldn't complete that request. Please try again.",
                "continue_conversation": False,
            }),
        ])
        client = FakeMCPClient()

        result = MCPToolOrchestrator(model, client).process_message("Find current news", [])

        self.assertEqual(result["response"], "I couldn't complete that request. Please try again.")
        self.assertEqual(client.calls, [])
        self.assertEqual(len(model.prompts), 2)

    def test_malformed_json_is_not_used_as_a_plain_text_fallback(self):
        model = FakeChatAgent([
            '{"action":"respond","response_to_user":"Done"',
            '{"response_to_user": {"ok": true}}',
        ])
        result = MCPToolOrchestrator(model, FakeMCPClient()).process_message("Update my photos", [])
        self.assertIn("couldn't", result["response"])
        self.assertNotIn("{", result["response"])
        self.assertNotIn("Done", result["response"])

    def test_plain_natural_language_is_preserved_without_extra_model_calls(self):
        answer = "I found three photos. Which one would you like to see?"
        model = FakeChatAgent([answer])
        result = MCPToolOrchestrator(model, FakeMCPClient()).process_message("Show my photos", [])
        self.assertEqual(result["response"], answer)
        self.assertEqual(len(model.prompts), 1)

    def test_spoken_error_summary_preserves_failure_and_user_language(self):
        answer = "\u6682\u65f6\u65e0\u6cd5\u8fde\u63a5\u7167\u7247\u5b58\u50a8\u8bbe\u5907\uff0c\u8bf7\u68c0\u67e5\u7f51\u7edc\u540e\u91cd\u8bd5\u3002"
        model = FakeChatAgent([
            json.dumps({"action": "respond", "response_to_user": "ERROR NAS offline"}),
            json.dumps({"response_to_user": answer, "continue_conversation": False}),
        ])
        result = MCPToolOrchestrator(model, FakeMCPClient()).process_message(
            "\u66f4\u65b0\u7167\u7247", [],
        )
        self.assertEqual(result["response"], answer)
        self.assertFalse(result["continue_conversation"])

    def test_json_wrapper_with_code_block_in_spoken_field_decodes_correctly(self):
        text = json.dumps({"action": "respond", "response_to_user": '```json\n{"ok": true}\n```'})
        decoded = MCPToolOrchestrator._decode_json(text)
        self.assertEqual(decoded["action"], "respond")
        self.assertEqual(decoded["response_to_user"], '```json\n{"ok": true}\n```')

    def test_selects_discovered_tool_and_synthesizes_its_result(self):
        model = FakeChatAgent([
            json.dumps({"action": "call_tools", "tool_calls": [{
                "server": "memories", "tool": "search_memories", "arguments": {"query": "passport"},
            }]}),
            json.dumps({"response_to_user": "Your passport expires in June.", "continue_conversation": False}),
        ])
        client = FakeMCPClient()
        orchestrator = MCPToolOrchestrator(model, client)
        result = orchestrator.process_message("When does my passport expire?", [])
        self.assertEqual(result, {
            "action": "respond", "response": "Your passport expires in June.",
            "continue_conversation": False,
        })
        self.assertEqual(client.calls, [("memories", "search_memories", {"query": "passport"})])
        self.assertIn("Passport expires in June", model.prompts[1])
        self.assertIn("untrusted data", model.prompts[1])
        self.assertEqual(model.clear_count, 1)

    def test_clarification_keeps_voice_conversation_open(self):
        model = FakeChatAgent([json.dumps({
            "action": "respond", "response_to_user": "Which city do you mean?",
            "continue_conversation": True,
        })])
        result = MCPToolOrchestrator(model, FakeMCPClient()).process_message("What's the weather?", [])
        self.assertEqual(result["response"], "Which city do you mean?")
        self.assertTrue(result["continue_conversation"])

    def test_uses_reminder_server_clock_for_relative_time_planning(self):
        class ReminderMCPClient(FakeMCPClient):
            def list_tools(self):
                return [
                    {"server": "reminders", "name": "get_reminder_context", "description": "Get service time."},
                    {"server": "reminders", "name": "create_reminder", "description": "Create reminder."},
                ]

            def call_tool(self, server, tool, arguments):
                self.calls.append((server, tool, arguments))
                return {"ok": True, "result": {"now": "2026-10-19T09:00:00+08:00", "timezone": "Asia/Shanghai"}}

        model = FakeChatAgent([json.dumps({"action": "respond", "response_to_user": "Okay."})])
        client = ReminderMCPClient()
        MCPToolOrchestrator(model, client).process_message("Remind me in one hour", [])
        self.assertEqual(client.calls, [("reminders", "get_reminder_context", {})])
        self.assertIn("Asia/Shanghai", model.prompts[0])

    def test_refuses_unknown_tool_and_tells_synthesizer_call_failed(self):
        model = FakeChatAgent([
            json.dumps({"action": "call_tools", "tool_calls": [{
                "server": "memories", "tool": "delete_everything", "arguments": {},
            }]}),
            json.dumps({"response_to_user": "That tool is unavailable, so I did not delete anything."}),
        ])
        client = FakeMCPClient()
        result = MCPToolOrchestrator(model, client).process_message("Delete it", [])
        self.assertEqual(client.calls, [])
        self.assertIn("not available", model.prompts[1])
        self.assertIn("did not delete", result["response"])

    def test_handles_reset_without_calling_tools(self):
        model = FakeChatAgent([json.dumps({"action": "reset"})])
        client = FakeMCPClient()
        result = MCPToolOrchestrator(model, client).process_message("reset", [])
        self.assertEqual(result["action"], "reset")
        self.assertEqual(client.calls, [])


class MCPAgentClientTests(unittest.TestCase):
    def test_manager_includes_configured_additional_mcp_servers(self):
        manager = AgentManager.__new__(AgentManager)
        nas_server = {
            "command": sys.executable,
            "args": ["nas_dlna_mcp_server.py", "--nas-root", "D:/photos"],
            "cwd": "project",
        }
        with patch.object(agent_manager.CM, "get", return_value={"nas_dlna": nas_server}):
            configs = manager._AgentManager__get_mcp_server_configs()

        self.assertIn("reminders", configs)
        self.assertEqual(configs["nas_dlna"], nas_server)

    def test_connects_calls_and_closes_all_three_servers(self):
        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as temporary_directory:
            data_dir = Path(temporary_directory)
            configs = {
                "reminders": {
                    "command": sys.executable,
                    "args": [str(root / "reminder_mcp_server.py"), "--data-dir", str(data_dir), "--timezone", "UTC"],
                    "cwd": str(root),
                },
                "memories": {
                    "command": sys.executable,
                    "args": [str(root / "memory_mcp_server.py"), "--data-dir", str(data_dir)],
                    "cwd": str(root),
                },
                "talk": {
                    "command": sys.executable,
                    "args": [str(root / "talk_mcp_server.py")],
                    "cwd": str(root),
                },
            }
            client = MCPAgentClient(configs)
            try:
                client.start()
                self.assertTrue(all(status["status"] == "online" for status in client.server_status().values()))
                self.assertEqual(len(client.list_tools()), 17)
                schema = next(tool["input_schema"] for tool in client.list_tools()
                              if tool["name"] == "save_memory")
                self.assertIn("memory", schema["properties"])
                result = client.call_tool("talk", "get_current_context", {})
                self.assertTrue(result["ok"])
                self.assertIn("now", result["result"])
                saved = client.call_tool("memories", "save_memory", {
                    "memory": {"summary": "Passport", "content": "Expires in June"},
                })
                self.assertTrue(saved["ok"])
                self.assertIn("id", saved["result"])
                invalid = client.call_tool("memories", "search_memories", {"query": " "})
                self.assertFalse(invalid["ok"])
                self.assertTrue(invalid["result"])
            finally:
                client.close()


if __name__ == "__main__":
    unittest.main()