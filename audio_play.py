from multiprocessing import Queue
from concurrent.futures import Future, wait as wait_for_futures
import pyaudio
from config_manager import CM
import threading
import queue
import itertools
import wave
import audioop
import os
import logging

class _PlaybackTask:
    def __init__(self, priority: int, seq: int, task_type: str, payload, on_complete=None, on_cancel=None,
                 completion=None, notify_empty: bool = True):
        self.priority = priority
        self.seq = seq
        self.task_type = task_type
        self.payload = payload
        self.on_complete = on_complete
        self.on_cancel = on_cancel
        self.completion = completion
        self.notify_empty = notify_empty

class AudioPlay:
    __default_instance = None

    def __init__(self, playQ:Queue, pa: pyaudio.PyAudio, emptyCb=None):
        self.__playQ = playQ
        self.__pa = pa
        self.__emptyCb = emptyCb
        self.__target_channels = CM.get('audio_play.channels', 1)
        self.__target_rate = CM.get('audio_play.sample_rate', 24000)
        # self.__stream = self.__pa.open(format=pyaudio.paInt16,
        #                                 channels=self.__target_channels, output_device_index=1,
        #                                 rate=self.__target_rate,
        #                                 frames_per_buffer=1024,
        #                                 output=True)
        self.__stream = self.__open_output_stream()
        self.__closed = False
        self.__activeEvent = threading.Event()
        self.__activeEvent.set()
        self.__playCompletedEvent = threading.Event()
        self.__playCompletedEvent.set()
        self.__request_queue: queue.PriorityQueue[tuple[int, int, _PlaybackTask]] = queue.PriorityQueue()
        self.__seq = itertools.count()
        self.__stop_event = threading.Event()
        self.__worker = threading.Thread(target=self.__playback_worker, daemon=True)
        self.__worker.start()
        self.__enable_empty_cb = True
        AudioPlay.__default_instance = self

    def __enqueue_task(self, priority: int, task_type: str, payload, on_complete=None, on_cancel=None,
                       completion=None, notify_empty: bool = True):
        seq = next(self.__seq)
        task = _PlaybackTask(
            priority=priority, seq=seq, task_type=task_type, payload=payload,
            on_complete=on_complete, on_cancel=on_cancel,
            completion=completion, notify_empty=notify_empty,
        )
        self.__request_queue.put((priority, seq, task))

    def __clear_pending_stream_buffer(self):
        pending_tasks = []
        while True:
            try:
                _, _, task = self.__request_queue.get_nowait()
            except queue.Empty:
                break
            if task.task_type != "stream":
                pending_tasks.append(task)
            elif task.on_cancel is not None:
                try:
                    task.on_cancel()
                except Exception:
                    logging.exception("Audio playback cancellation callback failed.")

        for task in pending_tasks:
            self.__request_queue.put((task.priority, task.seq, task))

        while not self.__playQ.empty():
            try:
                self.__playQ.get_nowait()
            except Exception:
                break

    def __open_output_stream(self):
        return self.__pa.open(format=pyaudio.paInt16,
                              channels=self.__target_channels,
                              rate=self.__target_rate,
                              frames_per_buffer=1024,
                              output=True)

    def __close_output_stream(self):
        stream = self.__stream
        self.__stream = None
        if stream is None:
            return
        try:
            stream.stop_stream()
        except OSError:
            logging.exception("Failed to stop audio output stream.")
        finally:
            try:
                stream.close()
            except OSError:
                logging.exception("Failed to close audio output stream.")

    def __write(self, payload):
        try:
            if self.__stream is None:
                logging.info("Reopening audio output after a device failure.")
                self.__stream = self.__open_output_stream()
            self.__stream.write(payload)
        except OSError:
            self.__close_output_stream()
            raise

    def __playback_worker(self):
        try:
            self.__run_playback()
        finally:
            self.__close_output_stream()

    def __run_playback(self):
        while not self.__stop_event.is_set():
            try:
                prio, _, task = self.__request_queue.get(timeout=0.1)
            except queue.Empty:
                continue

            if task.task_type == "stop":
                break

            self.__playCompletedEvent.clear()
            playback_succeeded = False
            try:
                if task.task_type == "wav":
                    # High-priority wav playback always clears buffered stream chunks first.
                    self.__clear_pending_stream_buffer()
                    self.__play_wav_file_via_stream(task.payload)
                    if task.completion is not None:
                        # Blocking writes may leave audio queued in the device.
                        try:
                            self.__stream.stop_stream()
                            self.__stream.start_stream()
                        except OSError:
                            self.__close_output_stream()
                            raise
                    playback_succeeded = True
                elif task.task_type == "stream":
                    # self.__activeEvent.wait()
                    self.__write(task.payload)
                    playback_succeeded = True
            except Exception as error:
                logging.exception("Audio playback task failed.")
                if task.completion is not None:
                    task.completion.set_exception(error)
            else:
                if task.completion is not None:
                    task.completion.set_result(None)
            finally:
                if not playback_succeeded and task.on_cancel is not None:
                    try:
                        task.on_cancel()
                    except Exception:
                        logging.exception("Audio playback cancellation callback failed.")
                if playback_succeeded and task.on_complete is not None:
                    try:
                        task.on_complete()
                    except Exception:
                        logging.exception("Audio playback completion callback failed.")
                self.__playCompletedEvent.set()
                if (task.notify_empty and self.__request_queue.empty()
                        and self.__emptyCb is not None and self.__enable_empty_cb):
                    self.__emptyCb()

    def __play_wav_file_via_stream(self, file_path: str):
        with wave.open(file_path, "rb") as wav_file:
            src_channels = wav_file.getnchannels()
            src_rate = wav_file.getframerate()
            src_width = wav_file.getsampwidth()
            rate_state = None
            nframes = wav_file.getnframes()
            print(f"Playing WAV: {file_path}, Channels: {src_channels}, Rate: {src_rate}, Width: {src_width}, Frames: {nframes}")

            while True:
                frames = wav_file.readframes(2048)
                if not frames:
                    break

                converted = frames

                if src_width != 2:
                    converted = audioop.lin2lin(converted, src_width, 2)

                if src_channels != self.__target_channels:
                    if src_channels == 2 and self.__target_channels == 1:
                        converted = audioop.tomono(converted, 2, 0.5, 0.5)
                    elif src_channels == 1 and self.__target_channels == 2:
                        converted = audioop.tostereo(converted, 2, 1.0, 1.0)
                    else:
                        raise ValueError(
                            f"Unsupported channel conversion: {src_channels} -> {self.__target_channels}"
                        )

                if src_rate != self.__target_rate:
                    converted, rate_state = audioop.ratecv(
                        converted,
                        2,
                        self.__target_channels,
                        src_rate,
                        self.__target_rate,
                        rate_state,
                    )

                self.__write(converted)

    def play_audio_slice(self, audio_data, on_complete=None, on_cancel=None):
        if audio_data is None:
            return
        self.__enqueue_task(
            priority=10, task_type="stream", payload=audio_data,
            on_complete=on_complete, on_cancel=on_cancel,
        )

    def play_wav_with_priority(self, file_path: str, priority: int = 0, *,
                               wait: bool = False, notify_empty: bool = True):
        if not file_path:
            if wait:
                raise ValueError("A WAV file path is required.")
            return
        if self.__stop_event.is_set():
            raise RuntimeError("Audio playback is closed.")
        if wait and threading.current_thread() is self.__worker:
            raise RuntimeError("Cannot wait for WAV playback from the playback worker.")
        completion: Future[None] | None = Future() if wait else None
        self.__enqueue_task(
            priority=priority, task_type="wav", payload=file_path,
            completion=completion, notify_empty=notify_empty,
        )
        if completion is not None:
            while not wait_for_futures((completion,), timeout=0.1).done:
                if self.__stop_event.is_set():
                    raise RuntimeError("Audio playback stopped before WAV playback completed.")
            completion.result()

    def activate(self):
        self.__activeEvent.set()

    def deactivate(self):
        self.__activeEvent.clear()
        self.__playCompletedEvent.wait()

    @classmethod
    def get_default_instance(cls):
        return cls.__default_instance

    def enable_empty_callback(self, enable: bool = True):
        self.__enable_empty_cb = enable

    def close(self):
        if getattr(self, "_AudioPlay__closed", False):
            return
        self.__closed = True
        stop_event = getattr(self, "_AudioPlay__stop_event", None)
        if stop_event is not None:
            stop_event.set()
        worker = getattr(self, "_AudioPlay__worker", None)
        is_alive = getattr(worker, "is_alive", None)
        if callable(is_alive) and is_alive():
            join = getattr(worker, "join", None)
            if callable(join) and worker is not threading.current_thread():
                # Only the worker may close the device; never race a blocking write.
                join()
        elif getattr(self, "_AudioPlay__stream", None) is not None:
            self.__close_output_stream()
        if AudioPlay.__default_instance is self:
            AudioPlay.__default_instance = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
    
    # def wait_play_completed(self):
    #     if self.__activeEvent.is_set():
    #         self.__playCompletedEvent.wait()


def request_priority_wav_playback(file_path: str, priority: int = 0) -> bool:
    instance = AudioPlay.get_default_instance()
    if instance is None:
        return False
    instance.play_wav_with_priority(file_path, priority=priority)
    return True
