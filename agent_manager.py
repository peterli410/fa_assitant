import os
import queue
import signal
import threading
from pathlib import Path
from queue import Queue
os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"

# os.environ["ALSA_OUTPUT_PCM"]="respeaker_play"
# os.environ["ALSA_INPUT_PCM"]="respeaker_cap"
os.environ["PA_HOSTAPI_ORDER"]="alsa,jack,oss"
os.environ["PA_ALSA_PLUGHW"]="1"

from config_manager import CM
from langchain_chat_agent import LangChainChatAgent
from transitions import Machine, State
from logger_output import AgentLogger
from agent_orchestrator import MCPToolOrchestrator
from mcp_agent_client import MCPAgentClient, default_server_configs
from wakeup_by_button import create_wakeup_by_button

class AgentManager:
    __states = [
            State(name = 'Idle', on_enter=['on_enter_idle']),
            State(name = 'Speaking', on_enter=['on_enter_speaking']),
            State(name = 'Listening', on_enter=['on_enter_listening']),
            State(name = 'Processing', on_enter=['on_enter_processing'])
    ]
    __transitions = [
                {'trigger': 'wake_up', 'source': 'Idle', 'dest': 'Listening'},
                {'trigger': 'start_listening', 'source': 'Idle', 'dest': 'Listening'},
                {'trigger': 'start_listening', 'source': 'Listening', 'dest': 'Listening'},
                {'trigger': 'start_speaking', 'source': 'Idle', 'dest': 'Speaking'},
                {'trigger': 'start_speaking', 'source': 'Listening', 'dest': 'Speaking'},
                {'trigger': 'start_listening', 'source': 'Speaking', 'dest': 'Listening'},
                {'trigger': 'timeout', 'source':'Listening', 'dest':'Idle'},
                {'trigger': 'process', 'source': ['Listening', 'Speaking', 'Idle'], 'dest': 'Processing'},
                {'trigger': 'start_listening', 'source': 'Processing', 'dest': 'Listening'},
                {'trigger': 'start_speaking', 'source': 'Processing', 'dest': 'Speaking'},
                {'trigger': 'reset', 'source': 'Processing', 'dest': 'Idle'},
                {'trigger': 'timeout', 'source': 'Processing', 'dest': 'Idle'},
                {'trigger': 'reset', 'source': 'Speaking', 'dest': 'Idle'},
                {'trigger': 'reset', 'source': 'Idle', 'dest': 'Idle'},
                {'trigger':'reset', 'source':'Listening', 'dest':'Idle'}
    ]
    def __init__(self):
        self.__recent_dialogue = []
        self.__stop_event = threading.Event()
        self.__wakeup_lock = threading.Lock()
        self.__closed = False
        self.__utils = __import__("utils")
        from audio_play import AudioPlay
        from audio_record import AudioRecord
        from pyaudio import PyAudio
        from text_to_speak import SpeechRequest, TextToSpeech
        from wakeup import create_wakeup
        # from wakeup_by_button import create_wakeup_by_button
        import speech_to_text_factory

        self.__PyAudio = PyAudio
        self.__AudioPlay = AudioPlay
        self.__AudioRecord = AudioRecord
        self.__wakeup_by_button = CM.get("wake_up.wakeup_by_button", False)
        self.__SpeechRequest = SpeechRequest
        self.__text2speach_queue = Queue()
        self.__audio_play_queue = Queue()
        self.__audio_record_queue = Queue()
        self.__speach2text_queue = Queue()
        self.__notification_ack_queue = Queue()
        self.__notification_ids_queued = set()
        self.__notification_lock = threading.Lock()
        self.__notification_stop = threading.Event()
        self.__initialize_usb_monitor()
        self.__pa = PyAudio()
        self.__audio_device_connected = bool(self.__respeaker_usb_paths)
        self.__audio_play = AudioPlay(self.__audio_play_queue, self.__pa, self.__play_empty_callback)
        # self.__audio_play.start()
        self.__text2speak = TextToSpeech(self.__audio_play_queue, self.__text2speach_queue, self.__audio_play)
        self.__text2speak.start()
        self.__audio_record = AudioRecord(self.__audio_record_queue, self.__pa, self.__silent_callback, self.__no_voice_detect_callback)
        self.__audio_record.start()
        self.__speech_to_text = speech_to_text_factory.create_speech_to_text(
            self.__audio_record_queue,
            self.__speach2text_queue,
            self.__speech_to_text_empty_callback,
        )
        self.__speech_to_text.start()
        if self.__wakeup_by_button:
            self.__wakeup_obj = create_wakeup_by_button(self.__wakeup_check)
        else:
            self.__wakeup_obj = create_wakeup(self.__pa, self.__wakeup_check)
        
        self.__wakeup_obj.start()
        self.__machine = Machine(model=self, states=self.__states, transitions=self.__transitions, initial='Idle')
        self.__timer = None
        self.__is_last_session_end = False

        self.__chat_agent = LangChainChatAgent(
            system_message=MCPToolOrchestrator.SYSTEM_INSTRUCTIONS,
            message_window_size=4,
            model=CM.create_model()
        )
        self.__mcp_client = MCPAgentClient(self.__get_mcp_server_configs())
        self.__mcp_client.start()
        self.__orchestrator = MCPToolOrchestrator(self.__chat_agent, self.__mcp_client)
        self.__notification_thread = threading.Thread(target=self.__poll_reminders, daemon=True)
        self.__notification_ack_thread = threading.Thread(target=self.__acknowledge_notifications, daemon=True)
        self.__notification_thread.start()
        self.__notification_ack_thread.start()
        self.__audio_device_monitor_thread = threading.Thread(
            target=self.__monitor_audio_device, daemon=True,
        )
        self.__audio_device_monitor_thread.start()
        AgentLogger.debug("AgentManager initialized.")

    @staticmethod
    def __has_respeaker_device(pa):
        for index in range(pa.get_device_count()):
            device = pa.get_device_info_by_index(index)
            if "respeaker" in str(device.get("name", "")).casefold():
                return True
        return False

    def __initialize_usb_monitor(self):
        import pyudev

        self.__udev_context = pyudev.Context()
        self.__usb_monitor = pyudev.Monitor.from_netlink(self.__udev_context)
        self.__usb_monitor.filter_by(subsystem="usb", device_type="usb_device")
        # Subscribe before enumerating so a reconnect during startup is not lost.
        self.__usb_monitor.start()
        self.__respeaker_usb_paths = {
            device.sys_path
            for device in self.__udev_context.list_devices(
                subsystem="usb", DEVTYPE="usb_device",
            )
            if self.__is_respeaker_usb_device(device)
        }

    @staticmethod
    def __is_respeaker_usb_device(device):
        if device.device_type != "usb_device":
            return False
        if "respeaker" in device.properties.get("ID_MODEL", "").casefold():
            return True
        try:
            return "respeaker" in device.attributes.asstring("product").casefold()
        except (KeyError, FileNotFoundError):
            # USB devices may disappear before their attributes can be read.
            return False
        except OSError as error:
            AgentLogger.error(f"Failed to read USB product descriptor {device.sys_path}: {error}")
        return False

    def __handle_usb_event(self, device):
        if device.action == "remove":
            # Removed devices no longer have readable sysfs product attributes.
            if device.sys_path in self.__respeaker_usb_paths:
                self.__respeaker_usb_paths.remove(device.sys_path)
                self.__audio_device_connected = False
                AgentLogger.info("ReSpeaker USB audio device disconnected (udev).")
        elif device.action == "add" and self.__is_respeaker_usb_device(device):
            if device.sys_path not in self.__respeaker_usb_paths:
                self.__respeaker_usb_paths.add(device.sys_path)
                self.__audio_device_connected = False
                AgentLogger.info("ReSpeaker USB audio device connected (udev).")

    def __monitor_audio_device(self):
        while not self.__stop_event.is_set():
            try:
                device = self.__usb_monitor.poll(timeout=2.0)
                if self.__stop_event.is_set():
                    break
                if device is not None:
                    self.__handle_usb_event(device)
                    continue
                # Allow ALSA to register the card and retry if it is not ready yet.
                if self.__respeaker_usb_paths and not self.__audio_device_connected:
                    self.__reinitialize_audio()
            except Exception as error:
                AgentLogger.error(f"ReSpeaker udev monitoring or audio recovery failed: {error}")
                self.__stop_event.wait(2.0)

    def __reinitialize_audio(self):
        AgentLogger.info("ReSpeaker USB audio device reconnected; reinitializing audio.")
        self.__wakeup_lock.acquire()
        old_pa = self.__pa
        old_wakeup = self.__wakeup_obj
        pa = None
        audio_play = None
        audio_record = None
        wakeup_obj = None
        try:
            self.__text2speak.deactivate()
            if not self.__wakeup_by_button:
                old_wakeup.stop()
            self.__audio_record.stop()
            self.__audio_play.close()
            try:
                old_pa.terminate()
            except Exception as error:
                AgentLogger.error(f"Failed to terminate previous PyAudio instance: {error}")

            pa = self.__PyAudio()
            if not self.__has_respeaker_device(pa):
                raise RuntimeError("ReSpeaker USB device is not yet available to PortAudio.")
            audio_play = self.__AudioPlay(
                self.__audio_play_queue, pa, self.__play_empty_callback,
            )
            audio_record = self.__AudioRecord(
                self.__audio_record_queue, pa,
                self.__silent_callback, self.__no_voice_detect_callback,
            )
            audio_record.start()
            if not self.__wakeup_by_button:
                from wakeup import create_wakeup
                wakeup_obj = create_wakeup(pa, self.__wakeup_check)

            self.__pa = pa
            self.__audio_play = audio_play
            self.__audio_record = audio_record
            self.__text2speak.set_audio_play_handle(audio_play)
            if wakeup_obj is not None:
                self.__wakeup_obj = wakeup_obj.start()

            if self.state == "Listening":
                audio_record.activate()
            if self.state == "Speaking":
                self.__text2speak.activate()
            self.__audio_device_connected = True
        except Exception:
            if wakeup_obj is not None:
                try:
                    wakeup_obj.stop()
                except Exception as error:
                    AgentLogger.error(f"Failed to stop replacement wake-up listener: {error}")
            if audio_record is not None:
                try:
                    audio_record.stop()
                except Exception as error:
                    AgentLogger.error(f"Failed to stop replacement audio recorder: {error}")
            if audio_play is not None:
                try:
                    audio_play.close()
                except Exception as error:
                    AgentLogger.error(f"Failed to close replacement audio player: {error}")
            if pa is not None:
                try:
                    pa.terminate()
                except Exception as error:
                    AgentLogger.error(f"Failed to terminate replacement PyAudio instance: {error}")
            raise
        finally:
            self.__wakeup_lock.release()

    def __get_mcp_server_configs(self):
        configs = default_server_configs(Path(__file__).resolve().parent)
        overrides = CM.get("mcp.servers", {})
        if isinstance(overrides, dict):
            for name, override in overrides.items():
                if isinstance(override, dict):
                    configs.setdefault(name, {})
                    configs[name].update(override)
        return configs

    def __append_recent_dialogue(self, role: str, speaker: str, content: str):
        turn = {
            "role": role,
            "speaker": speaker,
            "content": content,
        }
        self.__recent_dialogue.append(turn)
        self.__recent_dialogue = self.__recent_dialogue[-8:]

    def __speak_response(self, message: str, continue_conversation: bool = False):
        self.__append_recent_dialogue("assistant", "AgentManager", message)
        self.__is_last_session_end = not continue_conversation
        if self.state != 'Speaking':
            self.start_speaking()
        self.__text2speach_queue.put(self.__utils.prepare_text_for_tts(message))

    def __clear_text_to_speech_queue(self):
        while not self.__text2speach_queue.empty():
            try:
                self.__text2speach_queue.get_nowait()
            except queue.Empty:
                break

    def __handle_global_reset_command(self, message: str):
        AgentLogger.debug(f"Received global reset command: {message}")
        self.__recent_dialogue = []
        self.__is_last_session_end = True
        self.__text2speak.interrupt()
        self.__clear_text_to_speech_queue()
        with self.__notification_lock:
            self.__notification_ids_queued.clear()
        self.__chat_agent.clear_memory()
        system_reset_path = os.path.join(CM.get("raw_voice.file_path"), 'system_reset.wav')
        self.__utils.play_wav(system_reset_path)

        if self.state != "Idle":
            try:
                self.reset()
            except Exception as e:
                AgentLogger.error(f"Failed to reset AgentManager state: {e}")

    def __poll_reminders(self):
        interval = max(1.0, float(CM.get("mcp.reminder_poll_interval_seconds", 2)))
        while not self.__notification_stop.wait(interval):
            try:
                response = self.__mcp_client.call_tool("reminders", "get_pending_reminders", {})
                if not response["ok"]:
                    AgentLogger.error(f"Reminder polling failed: {response['result']}")
                    continue
                pending = response["result"].get("items", [])
                for notification in pending:
                    notification_id = notification.get("notification_id")
                    text = str(notification.get("reminder_content", "")).strip()
                    if not notification_id or not text:
                        continue
                    with self.__notification_lock:
                        if notification_id in self.__notification_ids_queued:
                            continue
                        self.__notification_ids_queued.add(notification_id)
                    chime_path = os.path.join(
                        CM.get("raw_voice.file_path"),
                        CM.get("reminder_audio.attention_chime", "station_chime.wav"),
                    )
                    try:
                        self.__audio_play.play_wav_with_priority(
                            chime_path, wait=True, notify_empty=False,
                        )
                    except Exception as error:
                        self.__release_notification(notification_id)
                        AgentLogger.error(f"Reminder chime playback failed: {error}")
                        continue
                    request = self.__SpeechRequest(
                        text,
                        on_played=lambda item_id=notification_id: self.__notification_ack_queue.put(item_id),
                        on_cancel=lambda item_id=notification_id: self.__release_notification(item_id),
                    )
                    self.__text2speach_queue.put(request)
                    if self.state not in {"Speaking", "Processing"}:
                        self.__is_last_session_end = True
                        self.start_speaking()
            except Exception as error:
                AgentLogger.error(f"Reminder polling error: {error}")

    def __release_notification(self, notification_id: str):
        with self.__notification_lock:
            self.__notification_ids_queued.discard(notification_id)

    def __acknowledge_notifications(self):
        while not self.__notification_stop.is_set():
            notification_id = self.__notification_ack_queue.get()
            if notification_id is None:
                break
            try:
                result = self.__mcp_client.call_tool(
                    "reminders", "acknowledge_reminder", {"notification_id": notification_id},
                )
                if not result["ok"]:
                    AgentLogger.error(f"Reminder acknowledgement failed: {result['result']}")
            except Exception as error:
                AgentLogger.error(f"Reminder acknowledgement error: {error}")
            finally:
                self.__release_notification(notification_id)

    def __process_mcp_messages(self):
        while not self.__stop_event.is_set():
            try:
                message = self.__speach2text_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if message is None:
                break
            if not isinstance(message, str) or not message.strip():
                continue
            message = message.strip()
            AgentLogger.debug(f"Received transcribed user message: {message}")
            try:
                if self.state != "Processing":
                    self.process()
                result = self.__orchestrator.process_message(message, self.__recent_dialogue)
                if result["action"] == "ignore":
                    self.start_listening()
                    continue
                if result["action"] == "reset":
                    self.__handle_global_reset_command(message)
                    continue
                self.__append_recent_dialogue("user", "user", message)
                self.__speak_response(
                    result["response"],
                    continue_conversation=result.get("continue_conversation", False),
                )
            except Exception as error:
                AgentLogger.error(f"Error processing transcribed user message: {error}")
                self.__append_recent_dialogue("user", "user", message)
                self.__speak_response("Sorry, I couldn't complete that request. Please try again.")

    def __wakeup_check(self):
        if not self.__wakeup_lock.acquire(blocking=False):
            return
        try:
            if self.state != "Idle":
                return
            self.__audio_record.deactivate()
            self.__text2speak.deactivate()
            self.__stop_timer()
            prompt_voice_path = os.path.join(CM.get("raw_voice.file_path"), 'voice_prompt.wav')
            self.__is_last_session_end = False
            self.__audio_play.play_wav_with_priority(
                prompt_voice_path, wait=True, notify_empty=False,
            )
            if self.__stop_event.is_set():
                return
            AgentLogger.debug("audio prompt playback completed")
            if self.state == "Idle":
                self.wake_up()
        except Exception as error:
            AgentLogger.error(f"Wake-up prompt failed: {error}")
            self.reset()
        finally:
            self.__wakeup_lock.release()

    def __reset_timer(self, timeout:int=60):
        self.__stop_timer()
        timer = threading.Timer(timeout, lambda: self.__timeout_callback(timer))
        timer.daemon = True
        self.__timer = timer
        self.__timer_state = self.state
        self.__timer.start()

    def __stop_timer(self):
        if self.__timer is not None:
            self.__timer.cancel()
            self.__timer = None

    def __silent_callback(self):
        AgentLogger.debug("Silence detected in AgentManager.")
        # self.__reset_timer()

    def __speech_to_text_empty_callback(self):
        AgentLogger.debug("Ignoring empty speech-to-text result.")
        if not self.__stop_event.is_set() and self.state == "Listening":
            self.start_listening()

    def __no_voice_detect_callback(self, count):
        AgentLogger.debug(f"No voice detected for {count} times.")
        # Listening expires by elapsed time, not the recorder's silence count.

    def __voice_detect_callback(self):
        AgentLogger.debug("Voice detected.")
        self.__stop_timer()

    def __timeout_callback(self, timer=None):
        if self.__stop_event.is_set() or (timer is not None and timer is not self.__timer):
            return
        AgentLogger.debug("Timer timed out.")
        if self.state == "Listening":
            self.__is_last_session_end = True
            self.timeout()
            reset_path = os.path.join(CM.get("raw_voice.file_path"), 'system_reset.wav')
            try:
                self.__audio_play.play_wav_with_priority(reset_path, notify_empty=False)
            except Exception as error:
                AgentLogger.error(f"Listening timeout reset sound failed: {error}")
        elif self.state == "Processing":
            self.timeout()

    def __play_empty_callback(self):
        # Never block the playback worker while wake-up waits for its prompt.
        if not self.__wakeup_lock.acquire(blocking=False):
            return
        try:
            AgentLogger.debug("Audio play queue is empty, stopping speaking.")
            if self.state == "Processing":
                return
            if self.__is_last_session_end:
                self.reset()
            else:
                self.start_listening()
        finally:
            self.__wakeup_lock.release()

    def on_enter_idle(self):
        AgentLogger.debug("Entering Idle state")
        # self.__audio_play.deactivate()
        self.__audio_record.deactivate()
        self.__text2speak.deactivate()
        self.__stop_timer()

    def on_enter_listening(self):
        AgentLogger.debug("Entering Listening state")
        # self.__audio_play.deactivate()
        self.__text2speak.deactivate()
        self.__audio_record.activate()
        if self.__timer is not None and self.__timer_state != "Listening":
            self.__stop_timer()
        if self.__timer is None:
            self.__reset_timer(30)

    def on_enter_speaking(self):
        AgentLogger.debug("Entering Speaking state")
        self.__audio_record.deactivate()
        self.__text2speak.activate()
        self.__stop_timer()

    def on_enter_processing(self):
        AgentLogger.debug("Entering Processing state")
        self.__reset_timer(120)
        # self.__audio_play.deactivate()
        self.__audio_record.deactivate()
        self.__text2speak.deactivate()
        voice_path = os.path.join(CM.get("raw_voice.file_path"), 'under_handling.wav')
        self.__utils.play_wav(voice_path, 1)

    def start(self):
        self.__process_mcp_messages()

    def stop(self):
        self.__stop_event.set()
        self.__notification_stop.set()
        self.__speach2text_queue.put(None)
        self.__notification_ack_queue.put(None)

    def close(self):
        if self.__closed:
            return
        self.__closed = True
        self.stop()
        monitor = getattr(self, "_AgentManager__audio_device_monitor_thread", None)
        if monitor is not None and monitor is not threading.current_thread():
            monitor.join()
        self.__stop_timer()
        for name, component, method in (
            ("wake-up", self.__wakeup_obj, "stop"),
            ("audio recording", self.__audio_record, "stop"),
            ("speech recognition", self.__speech_to_text, "stop"),
            ("text-to-speech", self.__text2speak, "stop"),
            ("audio playback", self.__audio_play, "close"),
            ("MCP client", self.__mcp_client, "close"),
        ):
            try:
                getattr(component, method)()
            except Exception as error:
                AgentLogger.error(f"Failed to stop {name}: {error}")
        try:
            self.__pa.terminate()
        except Exception as error:
            AgentLogger.error(f"Failed to terminate audio: {error}")


def main():
    manager = None

    def stop_service(signum, frame):
        AgentLogger.info("SIGTERM received; stopping AgentManager.")
        if manager is None:
            raise SystemExit(0)
        manager.stop()

    previous_sigterm = signal.signal(signal.SIGTERM, stop_service)
    try:
        manager = AgentManager()
        manager.start()
    except KeyboardInterrupt:
        AgentLogger.info("Ctrl+C received; stopping AgentManager.")
    finally:
        try:
            if manager is not None:
                manager.close()
        finally:
            signal.signal(signal.SIGTERM, previous_sigterm)


if __name__ == "__main__":
    main()
