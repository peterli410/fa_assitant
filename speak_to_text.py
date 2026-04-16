import whisper
from multiprocessing import Queue
from config_manager import CM
import threading

class SpeechToText:
    def __init__(self, audio_queue: Queue, text_queue: Queue):
        self._audio_queue = audio_queue
        self._text_queue = text_queue
        self._config()
    
    def _config(self):
        pass

    def start(self):
        threading.Thread(target=self._process_audio).start()

    def _process_audio(self):
        pass