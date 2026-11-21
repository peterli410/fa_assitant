from config_manager import CM
import whisper
from speak_to_text import SpeechToText
import pickle
import numpy as np

class WhisperSpeechToText(SpeechToText):
    def _config(self):
        self._model = whisper.load_model(CM.get("speak_to_text.whisper.model"))
    
    def _process_audio(self):
        while True:
            raw_audio = self._audio_queue.get()
            if raw_audio is None:
                if self._stop_event.is_set():
                    break
                continue
            audio = pickle.loads(raw_audio)
            #For whisper, sample rate: 16000, channel: 1, 16le
            audio_data = np.frombuffer(audio, np.int16).flatten().astype(np.float32) / 32768.0
            text = self._model.transcribe(
                audio_data,
                language="zh",
                task="transcribe",
                temperature=0,
                beam_size=5,
                best_of=5,
                condition_on_previous_text=True,
                )
            self._handle_result(text.get('text'))
    