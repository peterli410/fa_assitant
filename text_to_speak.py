from kokoro import KModel, KPipeline
from multiprocessing import Queue
from config_manager import CM
import numpy as np
import torch
import tqdm
import threading
import pickle
from audio_play import AudioPlay
from logger_output import AgentLogger

class TextToSpeech:
    def __init__(self, audio_queue:Queue, text_queue:Queue, audio_play_handle:AudioPlay, empty_cb):
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
        self.__model = KModel(repo_id=CM.get("text_to_speak.repo_id")).to(device).eval()
        self.__en_pipeline = KPipeline(lang_code='a', repo_id=CM.get("text_to_speak.repo_id"), model=False)
        self.__zh_pipeline = KPipeline(lang_code='z', repo_id=CM.get("text_to_speak.repo_id"), model=self.__model, en_callable=self.__en_callable)
        self.__text_queue = text_queue
        self.__audio_queue = audio_queue
        self.__voice = 'zf_001' if True else 'zm_010'
        self.__event = threading.Event()
        self.__event.set()
        self.__audio_play_handle = audio_play_handle
        self.__is_completed = threading.Event()
        self.__is_completed.set()
        self.__empty_cb = empty_cb

    def __en_callable(self, text):
        return next(self.__en_pipeline(text)).phonemes
    
    def __speed_callable(self, len_ps):
        speed = 0.8
        if len_ps <= 83:
            speed = 1
        elif len_ps < 183:
            speed = 1 - (len_ps - 83) / 500
        return speed * 1.1

    def __torch_float2_raw_audio(self, arr: torch.Tensor):
        data = arr.squeeze().cpu().detach().numpy()
        raw = (data * 32767).astype(np.int16).tobytes()
        return raw

    def __process(self):
        while True:
            self.__event.wait()
            text = self.__text_queue.get()
            if text is None:
                continue
            self.__is_completed.clear()
            while text is not None:
                generator = self.__zh_pipeline(text, voice=self.__voice, speed=self.__speed_callable)
                result = next(generator)
                data = result.audio
                raw_audio = self.__torch_float2_raw_audio(data)
                self.__audio_play_handle.play_audio_slice(raw_audio)
                AgentLogger.debug(f"Play audio completed")
                if not self.__text_queue.empty():
                    text = self.__text_queue.get()
                else:
                    text = None
                # self.__audio_queue.put(pickle.dumps(raw_audio))
            self.__is_completed.set()
            self.__empty_cb()
            # self.__audio_play_handle.activate()

    def start(self):
        threading.Thread(target=self.__process).start()
    
    def activate(self):
        self.__event.set()
    
    def deactivate(self):
        self.__event.clear()
        self.__is_completed.wait()
    
    # def wait_text2speech_completed(self):
    #     if self.__event.is_set():
    #         self.__is_completed.wait()