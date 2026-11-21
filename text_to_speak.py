from kokoro import KModel, KPipeline
from multiprocessing import Queue
from dataclasses import dataclass
from config_manager import CM
import numpy as np
import torch
import tqdm
import threading
import pickle
from audio_play import AudioPlay
from logger_output import AgentLogger
import re


@dataclass
class SpeechRequest:
    text: str
    on_played: object = None
    on_cancel: object = None


class TextToSpeech:
    MAX_CHARS_PER_CHUNK = 100

    def __init__(self, audio_queue:Queue, text_queue:Queue, audio_play_handle:AudioPlay, empty_cb=None):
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
        self.__cancel_event = threading.Event()
        self.__cancel_event.clear()
        self.__stop_event = threading.Event()
        self.__thread = None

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

    def __split_long_sentence(self, sentence: str) -> list[str]:
        sentence = sentence.strip()
        if len(sentence) <= self.MAX_CHARS_PER_CHUNK:
            return [sentence] if sentence else []

        chunks = []
        current = ""
        parts = re.split(r'(\s+)', sentence)
        for part in parts:
            if not part:
                continue
            if len(current) + len(part) <= self.MAX_CHARS_PER_CHUNK:
                current += part
                continue
            if current.strip():
                chunks.append(current.strip())
            current = part

            while len(current) > self.MAX_CHARS_PER_CHUNK:
                chunks.append(current[:self.MAX_CHARS_PER_CHUNK].strip())
                current = current[self.MAX_CHARS_PER_CHUNK:]

        if current.strip():
            chunks.append(current.strip())
        return chunks

    def __split_text_for_tts(self, text: str) -> list[str]:
        text = re.sub(r'\s+', ' ', (text or '').strip())
        if not text:
            return []

        chunks = []
        current = ""
        sentences = re.split(r'(?<=[\u3002\uff01\uff1f!?\uff1b;\uff1a:\n\.])\s*', text)
        for sentence in sentences:
            sentence = sentence.strip()
            if not sentence:
                continue
            if len(sentence) > self.MAX_CHARS_PER_CHUNK:
                if current:
                    chunks.append(current)
                    current = ""
                chunks.extend(self.__split_long_sentence(sentence))
                continue
            if not current:
                current = sentence
            elif len(current) + 1 + len(sentence) <= self.MAX_CHARS_PER_CHUNK:
                current = f"{current} {sentence}"
            else:
                chunks.append(current)
                current = sentence

        if current:
            chunks.append(current)
        return chunks

    def __speak_text(self, text: str, on_played=None, on_cancel=None):
        chunks = self.__split_text_for_tts(text)
        AgentLogger.debug(f"TTS split text into {len(chunks)} chunks.")
        if (len(chunks) == 0):
            if on_cancel is not None:
                on_cancel()
            return
        self.__audio_play_handle.enable_empty_callback(False)
        pending_audio = None
        for chunk in chunks:
            if self.__cancel_event.is_set():
                AgentLogger.debug("TTS playback interrupted before next chunk.")
                break
            generator = self.__zh_pipeline(chunk, voice=self.__voice, speed=self.__speed_callable)
            for result in generator:
                if self.__cancel_event.is_set():
                    AgentLogger.debug("TTS playback interrupted during chunk generation.")
                    break
                raw_audio = self.__torch_float2_raw_audio(result.audio)
                if pending_audio is not None:
                    self.__audio_play_handle.play_audio_slice(pending_audio)
                pending_audio = raw_audio
            AgentLogger.debug(f"TTS chunk completed: {chunk[:50]}")
            if self.__cancel_event.is_set():
                break
        if pending_audio is not None and not self.__cancel_event.is_set():
            self.__audio_play_handle.play_audio_slice(
                pending_audio, on_complete=on_played, on_cancel=on_cancel,
            )
        elif on_cancel is not None:
            on_cancel()
        self.__audio_play_handle.enable_empty_callback(True)

    def __process(self):
        while not self.__stop_event.is_set():
            self.__event.wait()
            if self.__stop_event.is_set():
                break
            request = self.__text_queue.get()
            if request is None:
                if self.__stop_event.is_set():
                    break
                continue
            self.__is_completed.clear()
            while request is not None:
                if isinstance(request, SpeechRequest):
                    text = request.text
                    on_played = request.on_played
                    on_cancel = request.on_cancel
                else:
                    text = request
                    on_played = None
                    on_cancel = None
                try:
                    self.__speak_text(text, on_played, on_cancel)
                except Exception:
                    AgentLogger.error("TTS failed while generating speech.")
                    if on_cancel is not None:
                        on_cancel()
                AgentLogger.debug(f"Play audio completed")
                if not self.__text_queue.empty():
                    request = self.__text_queue.get()
                else:
                    request = None
                # self.__audio_queue.put(pickle.dumps(raw_audio))
            self.__is_completed.set()
            self.__cancel_event.clear()
            if self.__empty_cb is not None:
                self.__empty_cb()
            # self.__audio_play_handle.activate()

    def start(self):
        self.__thread = threading.Thread(target=self.__process, daemon=True)
        self.__thread.start()
    
    def activate(self):
        self.__event.set()
    
    def deactivate(self):
        self.__event.clear()
        self.__is_completed.wait()

    def interrupt(self):
        self.__cancel_event.set()

    def set_audio_play_handle(self, audio_play_handle: AudioPlay):
        self.__audio_play_handle = audio_play_handle

    def stop(self):
        self.__cancel_event.set()
        self.__stop_event.set()
        self.__event.set()
        self.__text_queue.put(None)
        if self.__thread is not None and self.__thread.is_alive():
            self.__thread.join(timeout=1.0)
    
    # def wait_text2speech_completed(self):
    #     if self.__event.is_set():
    #         self.__is_completed.wait()
