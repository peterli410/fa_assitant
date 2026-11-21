import importlib
import itertools
import queue
import sys
from threading import Event, Lock, Thread
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch


def load_audio_without_hardware(module_name):
    pyaudio_stub = ModuleType("pyaudio")
    pyaudio_stub.PyAudio = object
    pyaudio_stub.paInt16 = 8
    audioop_stub = ModuleType("audioop")
    config_stub = ModuleType("config_manager")
    config_stub.CM = SimpleNamespace(get=lambda key, default=None: default)
    existing_module = sys.modules.pop(module_name, None)
    try:
        with patch.dict(sys.modules, {
            "pyaudio": pyaudio_stub,
            "audioop": audioop_stub,
            "config_manager": config_stub,
            "webrtcvad": ModuleType("webrtcvad"),
        }):
            return importlib.import_module(module_name)
    finally:
        sys.modules.pop(module_name, None)
        if existing_module is not None:
            sys.modules[module_name] = existing_module


class AudioDeliveryCallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.audio_play_type = load_audio_without_hardware("audio_play").AudioPlay

    def make_player(self):
        player = self.audio_play_type.__new__(self.audio_play_type)
        player._AudioPlay__request_queue = queue.PriorityQueue()
        player._AudioPlay__playQ = queue.Queue()
        player._AudioPlay__seq = itertools.count()
        player._AudioPlay__playCompletedEvent = Event()
        player._AudioPlay__playCompletedEvent.set()
        player._AudioPlay__stop_event = Event()
        player._AudioPlay__emptyCb = None
        player._AudioPlay__enable_empty_cb = True
        player._AudioPlay__worker = SimpleNamespace(join=lambda timeout: None)
        player._AudioPlay__stream = SimpleNamespace(stop_stream=lambda: None, close=lambda: None)
        return player

    def test_device_failure_discards_stream_and_next_task_reopens_output(self):
        player = self.make_player()
        failed_stream = Mock()
        failed_stream.write.side_effect = OSError(-9999, "Unanticipated host error")
        failed_stream.stop_stream.side_effect = OSError(-9988, "Stream closed")
        replacement = Mock()
        player._AudioPlay__stream = failed_stream
        player._AudioPlay__pa = Mock()
        player._AudioPlay__pa.open.return_value = replacement
        player._AudioPlay__target_channels = 1
        player._AudioPlay__target_rate = 24000
        failed = Mock()
        played = Mock()
        player.play_audio_slice(b"failed", on_cancel=failed)
        player.play_audio_slice(b"next prompt", on_complete=played)
        player._AudioPlay__enqueue_task(priority=20, task_type="stop", payload=None)
        with self.assertLogs(level="ERROR"):
            player._AudioPlay__playback_worker()
        failed.assert_called_once()
        failed_stream.close.assert_called_once()
        player._AudioPlay__pa.open.assert_called_once()
        replacement.write.assert_called_once_with(b"next prompt")
        played.assert_called_once()
        replacement.close.assert_called_once()

    def test_close_does_not_close_device_during_an_active_write(self):
        player = self.make_player()
        started = Event()
        release = Event()
        closed = Event()
        stream = Mock()

        def write(payload):
            started.set()
            if not release.wait(2):
                raise TimeoutError("Test did not release output write")
            self.assertFalse(closed.is_set())

        stream.write.side_effect = write
        stream.close.side_effect = closed.set
        player._AudioPlay__stream = stream
        player.play_audio_slice(b"audio")
        worker = Thread(target=player._AudioPlay__playback_worker)
        player._AudioPlay__worker = worker
        worker.start()
        closer = Thread(target=player.close)
        try:
            self.assertTrue(started.wait(1))
            closer.start()
            self.assertTrue(player._AudioPlay__stop_event.wait(1))
            self.assertFalse(closed.is_set())
        finally:
            release.set()
            worker.join(timeout=3)
            if closer.ident is not None:
                closer.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(closer.is_alive())
        stream.close.assert_called_once()

    def test_clearing_pending_stream_releases_notification_for_retry(self):
        player = self.make_player()
        cancelled = Event()
        player._AudioPlay__enqueue_task(
            priority=10, task_type="stream", payload=b"reminder audio",
            on_cancel=cancelled.set,
        )
        player._AudioPlay__clear_pending_stream_buffer()
        self.assertTrue(cancelled.is_set())

    def test_device_write_failure_cancels_slice_and_keeps_worker_alive(self):
        player = self.make_player()
        cancelled = Event()
        player._AudioPlay__stream.write = lambda payload: (_ for _ in ()).throw(OSError("device unavailable"))
        player._AudioPlay__request_queue.put((10, 0, SimpleNamespace(
            task_type="stream", payload=b"reminder audio", on_complete=None, on_cancel=cancelled.set,
            completion=None, notify_empty=True,
        )))
        player._AudioPlay__request_queue.put((20, 1, SimpleNamespace(
            task_type="stop", payload=None, on_complete=None, on_cancel=None,
        )))
        with self.assertLogs(level="ERROR"):
            player._AudioPlay__playback_worker()
        self.assertTrue(cancelled.is_set())
        self.assertTrue(player._AudioPlay__playCompletedEvent.is_set())

    def test_waiting_wav_finishes_after_device_drain_without_empty_callback(self):
        player = self.make_player()
        started = Event()
        release = Event()
        finished = Event()
        events = []
        errors = []
        player._AudioPlay__emptyCb = Mock()
        player._AudioPlay__stream.stop_stream = lambda: events.append("drained")
        player._AudioPlay__stream.start_stream = lambda: events.append("restarted")

        def play_file(path):
            started.set()
            if not release.wait(2):
                raise TimeoutError("Test did not release WAV playback")
            events.append("written")

        def request_playback():
            try:
                player.play_wav_with_priority("prompt.wav", wait=True, notify_empty=False)
                events.append("returned")
            except Exception as error:
                errors.append(error)
            finally:
                finished.set()

        player._AudioPlay__play_wav_file_via_stream = play_file
        worker = Thread(target=player._AudioPlay__playback_worker)
        caller = Thread(target=request_playback)
        worker.start()
        caller.start()
        try:
            self.assertTrue(started.wait(1), errors)
            self.assertFalse(finished.is_set())
            release.set()
            self.assertTrue(finished.wait(1))
            self.assertEqual(errors, [])
            self.assertEqual(events, ["written", "drained", "restarted", "returned"])
            player._AudioPlay__emptyCb.assert_not_called()
        finally:
            release.set()
            player._AudioPlay__stop_event.set()
            caller.join(timeout=2)
            worker.join(timeout=2)

    def test_waiting_wav_reports_playback_failure(self):
        player = self.make_player()
        player._AudioPlay__play_wav_file_via_stream = Mock(side_effect=OSError("device unavailable"))
        worker = Thread(target=player._AudioPlay__playback_worker)
        worker.start()
        try:
            with self.assertLogs(level="ERROR"):
                with self.assertRaisesRegex(OSError, "device unavailable"):
                    player.play_wav_with_priority("prompt.wav", wait=True, notify_empty=False)
        finally:
            player._AudioPlay__stop_event.set()
            worker.join(timeout=2)

    def test_waiting_prompt_recovers_on_next_request_after_write_or_drain_failure(self):
        for failure_stage in ("write", "drain"):
            with self.subTest(failure_stage=failure_stage):
                player = self.make_player()
                broken = Mock()
                if failure_stage == "write":
                    broken.write.side_effect = OSError(-9999, "Unanticipated host error")
                else:
                    broken.stop_stream.side_effect = OSError(-9999, "Unanticipated host error")
                replacement = Mock()
                player._AudioPlay__stream = broken
                player._AudioPlay__pa = Mock()
                player._AudioPlay__pa.open.return_value = replacement
                player._AudioPlay__target_channels = 1
                player._AudioPlay__target_rate = 24000
                player._AudioPlay__play_wav_file_via_stream = lambda path: player._AudioPlay__write(b"prompt")
                worker = Thread(target=player._AudioPlay__playback_worker)
                player._AudioPlay__worker = worker
                worker.start()
                try:
                    with self.assertLogs(level="ERROR"):
                        with self.assertRaises(OSError):
                            player.play_wav_with_priority("first.wav", wait=True, notify_empty=False)
                    player.play_wav_with_priority("next.wav", wait=True, notify_empty=False)
                    replacement.write.assert_called_once_with(b"prompt")
                    replacement.start_stream.assert_called_once()
                    broken.close.assert_called_once()
                finally:
                    player.close()


class AudioRecordingPauseTests(unittest.TestCase):
    values = {
        "audio_record.chunk_duration_ms": 30,
        "audio_record.silence_duration_ms": 300,
        "audio_record.sample_rate": 16000,
        "audio_record.min_voice_duration_ms": 300,
        "audio_record.no_voice_reminder_ms": 3000,
    }

    def make_recorder(self, owns_stream=True):
        module = load_audio_without_hardware("audio_record")
        recorder = module.AudioRecord.__new__(module.AudioRecord)
        recorder._AudioRecord__stream = Mock()
        recorder._AudioRecord__stream_lock = Lock()
        recorder._AudioRecord__pa = Mock()
        recorder._AudioRecord__owns_stream = owns_stream
        recorder._AudioRecord__closed = False
        recorder._AudioRecord__is_stop = False
        recorder._AudioRecord__pending = True
        recorder._AudioRecord__active_event = Event()
        recorder._AudioRecord__active_event.set()
        recorder._AudioRecord__stop_event = Event()
        recorder._AudioRecord__wait_completed = Event()
        recorder._AudioRecord__chunk_size = 480
        recorder._AudioRecord__vad = Mock(is_speech=Mock(return_value=False))
        recorder._AudioRecord__no_voice_detect_cb = Mock()
        recorder._AudioRecord__silent_cb = Mock()
        recorder._AudioRecord__audio_queue = queue.Queue()

        def read(*args, **kwargs):
            recorder._AudioRecord__is_stop = True
            return b"\x00\x00"

        recorder._AudioRecord__stream.read.side_effect = read
        recorder._AudioRecord__pa.open.return_value.read.side_effect = read
        recorder.activate()
        self.addCleanup(recorder.stop)
        return module, recorder

    def test_start_and_read_failures_reopen_owned_stream(self):
        for stage in ("start_stream", "read"):
            with self.subTest(stage=stage):
                module, recorder = self.make_recorder()
                broken = recorder._AudioRecord__stream
                getattr(broken, stage).side_effect = OSError(-9999, "Unanticipated host error")
                replacement = recorder._AudioRecord__pa.open.return_value
                with patch.object(module.CM, "get", side_effect=self.values.get):
                    with self.assertLogs(level="ERROR"):
                        recorder._AudioRecord__process()
                broken.close.assert_called_once()
                replacement.start_stream.assert_called_once()
                replacement.read.assert_called_once()
                self.assertFalse(recorder._AudioRecord__pa.open.call_args.kwargs["start"])
                self.assertTrue(recorder._AudioRecord__wait_completed.is_set())
                self.assertTrue(recorder._AudioRecord__audio_queue.empty())

    def test_failed_reopen_is_retried(self):
        module, recorder = self.make_recorder()
        recorder._AudioRecord__stream.start_stream.side_effect = OSError("device unavailable")
        replacement = recorder._AudioRecord__pa.open.return_value
        recorder._AudioRecord__pa.open.side_effect = [OSError("ALSA not ready"), replacement]
        with patch.object(module.CM, "get", side_effect=self.values.get):
            with self.assertLogs(level="ERROR"):
                recorder._AudioRecord__process()
        self.assertEqual(recorder._AudioRecord__pa.open.call_count, 2)
        replacement.read.assert_called_once()

    def test_read_failure_discards_partial_speech(self):
        module, recorder = self.make_recorder()
        recorder._AudioRecord__stream.read.side_effect = [
            b"\x01\x01", OSError("device unavailable"),
        ]
        recorder._AudioRecord__vad.is_speech.side_effect = [True, False]
        values = dict(self.values, **{
            "audio_record.silence_duration_ms": 30,
            "audio_record.min_voice_duration_ms": 30,
        })
        with patch.object(module.CM, "get", side_effect=values.get):
            with self.assertLogs(level="ERROR"):
                recorder._AudioRecord__process()
        recorder._AudioRecord__silent_cb.assert_not_called()
        self.assertTrue(recorder._AudioRecord__audio_queue.empty())

    def test_shutdown_interrupts_retry_delay(self):
        module, recorder = self.make_recorder(owns_stream=False)
        recorder._AudioRecord__stream.start_stream.side_effect = OSError("device unavailable")
        waiting = Event()
        stop_event = recorder._AudioRecord__stop_event
        original_wait = stop_event.wait

        def wait_for_stop(delay):
            self.assertEqual(delay, 0.5)
            waiting.set()
            return original_wait(5)

        with patch.object(module.CM, "get", side_effect=self.values.get):
            with patch.object(stop_event, "wait", side_effect=wait_for_stop):
                with self.assertLogs(level="ERROR"):
                    recorder.start()
                    try:
                        self.assertTrue(waiting.wait(1))
                        recorder.stop()
                    finally:
                        recorder.stop()
        self.assertFalse(recorder._AudioRecord__worker.is_alive())
        recorder._AudioRecord__stream.read.assert_not_called()

    def test_borrowed_stream_is_retried_without_closing_or_replacing_it(self):
        module, recorder = self.make_recorder(owns_stream=False)
        stream = recorder._AudioRecord__stream
        stream.start_stream.side_effect = [OSError(-9999, "Unanticipated host error"), None]
        with patch.object(module.CM, "get", side_effect=self.values.get):
            with self.assertLogs(level="ERROR"):
                recorder._AudioRecord__process()
        self.assertEqual(stream.start_stream.call_count, 2)
        stream.read.assert_called_once()
        stream.close.assert_not_called()
        recorder._AudioRecord__pa.open.assert_not_called()

    def test_pause_failure_does_not_kill_worker(self):
        module, recorder = self.make_recorder()
        recorder._AudioRecord__pending = True
        broken = recorder._AudioRecord__stream

        def fail_pause():
            recorder.activate()
            raise OSError("device unavailable")

        broken.stop_stream.side_effect = fail_pause
        with patch.object(module.CM, "get", side_effect=self.values.get):
            with self.assertLogs(level="ERROR"):
                recorder._AudioRecord__process()
        broken.close.assert_called_once()
        recorder._AudioRecord__pa.open.return_value.read.assert_called_once()

    def test_persistent_failure_can_be_deactivated_and_stopped(self):
        module, recorder = self.make_recorder(owns_stream=False)
        stream = recorder._AudioRecord__stream
        failed = Event()

        def fail_start():
            failed.set()
            raise OSError(-9999, "Unanticipated host error")

        stream.start_stream.side_effect = fail_start
        with patch.object(module.CM, "get", side_effect=self.values.get):
            with self.assertLogs(level="ERROR"):
                recorder.start()
                try:
                    self.assertTrue(failed.wait(1))
                    deactivated = Event()
                    deactivator = Thread(target=lambda: (recorder.deactivate(), deactivated.set()))
                    deactivator.start()
                    self.assertTrue(deactivated.wait(1))
                    deactivator.join(timeout=1)
                    self.assertTrue(recorder._AudioRecord__worker.is_alive())
                finally:
                    recorder.stop()
        self.assertFalse(recorder._AudioRecord__worker.is_alive())
        stream.read.assert_not_called()
        stream.close.assert_not_called()
        recorder._AudioRecord__pa.open.assert_not_called()

    def test_input_stream_is_stopped_while_waiting_for_activation(self):
        module = load_audio_without_hardware("audio_record")
        recorder = module.AudioRecord.__new__(module.AudioRecord)
        paused = Event()
        events = []
        stream = Mock()

        def stop_stream():
            events.append("stopped")
            paused.set()

        def read(*args, **kwargs):
            events.append("read")
            recorder._AudioRecord__is_stop = True
            return b"\x00\x00"

        stream.stop_stream.side_effect = stop_stream
        stream.start_stream.side_effect = lambda: events.append("started")
        stream.read.side_effect = read
        recorder._AudioRecord__stream = stream
        recorder._AudioRecord__stream_lock = Lock()
        recorder._AudioRecord__owns_stream = False
        recorder._AudioRecord__closed = False
        recorder._AudioRecord__is_stop = False
        recorder._AudioRecord__pending = True
        recorder._AudioRecord__active_event = Event()
        recorder._AudioRecord__stop_event = Event()
        recorder._AudioRecord__wait_completed = Event()
        recorder._AudioRecord__chunk_size = 480
        recorder._AudioRecord__vad = Mock(is_speech=Mock(return_value=False))
        values = {
            "audio_record.chunk_duration_ms": 30,
            "audio_record.silence_duration_ms": 300,
            "audio_record.sample_rate": 16000,
            "audio_record.min_voice_duration_ms": 300,
            "audio_record.no_voice_reminder_ms": 3000,
        }
        with patch.object(module.CM, "get", side_effect=values.get):
            recorder.start()
            try:
                self.assertTrue(paused.wait(1))
                stream.start_stream.assert_not_called()
                stream.read.assert_not_called()
                recorder.activate()
                recorder._AudioRecord__worker.join(timeout=1)
                self.assertFalse(recorder._AudioRecord__worker.is_alive())
                self.assertEqual(events, ["stopped", "started", "read"])
            finally:
                recorder.stop()


if __name__ == "__main__":
    unittest.main()