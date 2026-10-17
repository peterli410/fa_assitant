import threading
import webrtcvad
import pyaudio
from config_manager import CM
from multiprocessing import Queue, Event
from logger_output import AgentLogger
import collections
import pickle

class AudioRecord:
    def __init__(self, audio_queue: Queue, pa: pyaudio.PyAudio, silent_cb, no_voice_detect_cb, input_stream=None):
        self.__audio_queue = audio_queue
        self.__vad = webrtcvad.Vad()
        self.__chunk_size = int(CM.get("audio_record.sample_rate") * CM.get("audio_record.chunk_duration_ms") / 1000)
        self.__vad.set_mode(CM.get("audio_record.vad_mode", 3))
        self.__stream = input_stream
        self.__owns_stream = input_stream is None
        if self.__stream is None:
            # self.__stream = pa.open(format=pyaudio.paInt16, channels=CM.get("audio_record.channels"), input_device_index=0,
            #                         rate=CM.get("audio_record.sample_rate"),
            #                         input=True, frames_per_buffer=self.__chunk_size)
            self.__stream = pa.open(format=pyaudio.paInt16, channels=CM.get("audio_record.channels"),
                                    rate=CM.get("audio_record.sample_rate"),
                                    input=True, frames_per_buffer=self.__chunk_size)
        self.__active_event = Event()
        self.__active_event.clear()
        self.__pending = True
        self.__is_stop = False
        self.__wait_completed = Event()
        self.__wait_completed.set()
        self.__silent_cb = silent_cb
        self.__no_voice_detect_cb = no_voice_detect_cb

    def deactivate(self):
        self.__pending = True
        self.__active_event.clear()
        self.__wait_completed.wait()

    def activate(self):
        self.__pending = False
        self.__active_event.set()

    def start(self):
        threading.Thread(target=self.__process).start()

    # def wait_record_completed(self):
    #     if self.__active_event.is_set():
    #         self.__wait_completed.wait()

    def __process(self):
        is_detected = False
        AgentLogger.info("* recording")
        frame_buffer = []
        chunk_duration = CM.get("audio_record.chunk_duration_ms")
        silence_duration = CM.get("audio_record.silence_duration_ms")
        sample_rate = CM.get("audio_record.sample_rate")
        min_voice_duration = CM.get("audio_record.min_voice_duration_ms")
        no_voice_detect = CM.get("audio_record.no_voice_reminder_ms")
        no_voice_detect_count = 0
        total_no_voice_detect_count = 0
        frames = collections.deque(maxlen=silence_duration // chunk_duration)
        while self.__is_stop == False:
            if self.__pending == True:
                AgentLogger.info("Pending")
                total_no_voice_detect_count = 0
                no_voice_detect_count = 0
                self.__wait_completed.set()
                self.__active_event.wait()
                frames.clear()
                frame_buffer.clear()
                # if self.__owns_stream:
                #     self.__stream.stop_stream()
                #     self.__stream.start_stream()
                # elif hasattr(self.__stream, "clear"):
                #     self.__stream.clear()
                self.__stream.stop_stream()
                self.__stream.start_stream()
                AgentLogger.info("Audio stream exit pending")
            self.__wait_completed.clear()
            chunk = self.__stream.read(self.__chunk_size, exception_on_overflow=False)
            is_speech = self.__vad.is_speech(chunk, sample_rate)
            if is_detected == False and is_speech == False:
                self.__wait_completed.set()
                no_voice_detect_count += 1
                if no_voice_detect_count >= no_voice_detect // chunk_duration:
                    total_no_voice_detect_count += 1
                    self.__no_voice_detect_cb(total_no_voice_detect_count)
                    no_voice_detect_count = 0
                    AgentLogger.info("No expected voice detected.")
                continue
            is_detected = True
            frame_buffer.append(chunk)
            frames.append(is_speech)
            if all(speech==False for speech in frames):
                AgentLogger.info("Silence detected")
                self.__silent_cb()
                if len(frame_buffer) * chunk_duration < min_voice_duration:
                    frames.clear()
                    frame_buffer.clear()
                    is_detected = False
                    self.__wait_completed.set()
                    continue
                else:
                    self.__audio_queue.put(pickle.dumps(b''.join(frame_buffer)))
                    is_detected = False
                    frame_buffer.clear()
                    frames.clear()
                    self.__pending = True
                    self.__active_event.clear()
                self.__wait_completed.set()
