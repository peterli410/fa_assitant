from speak_to_text import SpeechToText
from config_manager import CM
import pickle
from funasr import AutoModel
import numpy as np
import time

class FunASRSpeechToText(SpeechToText):
    def _config(self):
        self._model = AutoModel(model = CM.get("speak_to_text.funASR.model"), vad_model = 'fsmn-vad', punc_model='ct-punc')

    def _process_audio(self):
        while True:
            raw_audio = self._audio_queue.get()
            if raw_audio is None:
                if self._stop_event.is_set():
                    break
                continue
            audio = pickle.loads(raw_audio)
            # For funASR, sample rate: 16000, channel: 1, 16le
            audio_data = np.frombuffer(audio, np.int16).flatten().astype(np.float32) / 32768.0
            print(f'before speech to text {time.time()}')
            text = self._model.generate(audio_data, sample_rate=16000)
            print(f'after speech to text {time.time()}')
            result = text[0].get('text') if text else None
            self._handle_result(result)
