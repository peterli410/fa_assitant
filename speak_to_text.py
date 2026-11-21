from multiprocessing import Queue
from config_manager import CM
import threading

class SpeechToText:
    def __init__(self, audio_queue: Queue, text_queue: Queue, empty_callback=None):
        self._audio_queue = audio_queue
        self._text_queue = text_queue
        self._empty_callback = empty_callback
        self._stop_event = threading.Event()
        self._thread = None
        self._config()
    
    def _config(self):
        pass

    def start(self):
        self._thread = threading.Thread(target=self._process_audio, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        self._audio_queue.put(None)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def _process_audio(self):
        pass

    def _handle_result(self, text):
        if text is None or not str(text).strip():
            if self._empty_callback is not None:
                self._empty_callback()
            return
        self._text_queue.put(text)