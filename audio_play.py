from multiprocessing import Queue
import pyaudio
from config_manager import CM
import threading
import queue
import itertools
import wave
import audioop
import os

class _PlaybackTask:
    def __init__(self, priority: int, seq: int, task_type: str, payload):
        self.priority = priority
        self.seq = seq
        self.task_type = task_type
        self.payload = payload

class AudioPlay:
    __default_instance = None

    def __init__(self, playQ:Queue, pa: pyaudio.PyAudio, emptyCb=None):
        self.__playQ = playQ
        self.__pa = pa
        self.__emptyCb = emptyCb
        self.__target_channels = CM.get('audio_play.channels', 1)
        self.__target_rate = CM.get('audio_play.sample_rate', 24000)
        self.__stream = self.__pa.open(format=pyaudio.paInt16, output_device_index=1,
                                        channels=self.__target_channels,
                                        rate=self.__target_rate,
                                        frames_per_buffer=1024,
                                        output=True)
        #self.__stream = self.__pa.open(format=pyaudio.paInt16,
        #                               channels=self.__target_channels,
        #                               rate=self.__target_rate,
        #                               frames_per_buffer=1024,
        #                               output=True)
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

    def __enqueue_task(self, priority: int, task_type: str, payload):
        seq = next(self.__seq)
        task = _PlaybackTask(priority=priority, seq=seq, task_type=task_type, payload=payload)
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

        for task in pending_tasks:
            self.__request_queue.put((task.priority, task.seq, task))

        while not self.__playQ.empty():
            try:
                self.__playQ.get_nowait()
            except Exception:
                break

    def __playback_worker(self):
        while not self.__stop_event.is_set():
            try:
                prio, _, task = self.__request_queue.get(timeout=0.1)
            except queue.Empty:
                continue

            if task.task_type == "stop":
                break

            self.__playCompletedEvent.clear()
            if task.task_type == "wav" and prio > 0:
                # If a high-priority wav playback is requested, clear the pending stream buffer first.
                self.__clear_pending_stream_buffer()
                self.__play_wav_file_via_stream(task.payload)
                continue
            try:
                if task.task_type == "wav" and prio == 0:
                    # High-priority wav playback always clears buffered stream chunks first.
                    self.__clear_pending_stream_buffer()
                    self.__play_wav_file_via_stream(task.payload)
                elif task.task_type == "stream":
                    # self.__activeEvent.wait()
                    self.__stream.write(task.payload)
            finally:
                self.__playCompletedEvent.set()
                if self.__request_queue.empty() and self.__emptyCb is not None and self.__enable_empty_cb:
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

                self.__stream.write(converted)

    def play_audio_slice(self, audio_data):
        if audio_data is None:
            return
        self.__enqueue_task(priority=10, task_type="stream", payload=audio_data)

    def play_wav_with_priority(self, file_path: str, priority: int = 0):
        if not file_path:
            return
        self.__enqueue_task(priority=priority, task_type="wav", payload=file_path)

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

    def __del__(self):
        self.__stop_event.set()
        self.__enqueue_task(priority=-1, task_type="stop", payload=None)
        self.__worker.join(timeout=1.0)
        self.__stream.stop_stream()
        self.__stream.close()
        if AudioPlay.__default_instance is self:
            AudioPlay.__default_instance = None
        print("AudioPlay resources released")
    
    # def wait_play_completed(self):
    #     if self.__activeEvent.is_set():
    #         self.__playCompletedEvent.wait()


def request_priority_wav_playback(file_path: str, priority: int = 0) -> bool:
    instance = AudioPlay.get_default_instance()
    if instance is None:
        return False
    instance.play_wav_with_priority(file_path, priority=priority)
    return True
