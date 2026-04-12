import whisper
from multiprocessing import Queue
from config_manager import CM
import pickle
import numpy as np
import threading

class SpeechToText:
    def __init__(self, audio_queue: Queue, text_queue: Queue):
        self.__model = whisper.load_model(CM.get("speak_to_text.model"))
        self.__audio_queue = audio_queue
        self.__text_queue = text_queue

    def start(self):
        threading.Thread(target=self.__process_audio).start()

    def __process_audio(self):
        while True:
            raw_audio = self.__audio_queue.get()
            if raw_audio is None:
                continue
            audio = pickle.loads(raw_audio)
            #For whisper, sample rate: 16000, channel: 1, 16le
            audio_data = np.frombuffer(audio, np.int16).flatten().astype(np.float32) / 32768.0
            text = self.__model.transcribe(
                audio_data,
                language="zh",
                task="transcribe",
                temperature=0,
                beam_size=5,
                best_of=5,  # t=0 时实际上不会用到，但留着也没关系
                condition_on_previous_text=True,
                )
            self.__text_queue.put(text['text'])