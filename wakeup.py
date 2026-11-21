from abc import ABC, abstractmethod
import os
from pathlib import Path
import struct
import threading
import time
from typing import Iterable, List, Optional

import pyaudio
try:
    import pvporcupine as pv
except Exception:
    pv = None

from const import ROOT_PATH
from config_manager import CM
from logger_output import logger


class BaseWakeUp(ABC):
    def __init__(self, pa: pyaudio.PyAudio, cb, debounce_seconds: float = 0.8, input_stream=None):
        self._pa = pa
        self._cb = cb
        self._debounce_seconds = debounce_seconds
        self._last_detection_at = 0
        self._stream = input_stream
        self._owns_stream = input_stream is None
        self._thread = None
        self._is_running = False
        self.sample_rate = 16000
        self.frame_length = 1280

    def start(self):
        if self._stream is None:
            self._stream = self._pa.open(
                rate=self.sample_rate,
                channels=1,
                format=pyaudio.paInt16,
                input=True,
                input_device_index=0,
                frames_per_buffer=self.frame_length
            )
        self._is_running = True
        self._thread = threading.Thread(target=self._word_detect_task, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._is_running = False
        if self._stream is not None and self._owns_stream:
            try:
                self._stream.stop_stream()
            except Exception:
                logger.exception("failed to stop wake-up audio stream")
            try:
                self._stream.close()
            except Exception:
                logger.exception("failed to close wake-up audio stream")
            self._stream = None
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)
        self._release()

    def _word_detect_task(self):
        while self._is_running:
            try:
                pcm = self._stream.read(self.frame_length, exception_on_overflow=False)
                keyword = self._detect(pcm)
                if keyword is None:
                    continue

                now = time.time()
                if now - self._last_detection_at < self._debounce_seconds:
                    continue

                self._last_detection_at = now
                logger.info("detected keyword: %s", keyword)
                self._cb()
            except Exception as exc:
                logger.exception("wake word detection failed: %s", exc)
                time.sleep(0.1)

    @abstractmethod
    def _detect(self, pcm: bytes) -> Optional[str]:
        pass

    def _release(self):
        pass

    @staticmethod
    def _resolve_path(path_value: str) -> str:
        path = Path(path_value)
        if path.is_absolute():
            return str(path)
        return str(ROOT_PATH / path)


class PicoWakeUp(BaseWakeUp):
    def __init__(self, pa: pyaudio.PyAudio, cb, input_stream=None):
        if pv is None:
            raise RuntimeError(
                "picovoice backend selected, but pvporcupine is missing. "
                "Install it with `pip install pvporcupine`, or set wake_up.api_type to openwakeword."
            )
        super().__init__(
            pa,
            cb,
            debounce_seconds=CM.get(
                "wake_up.picovoice.debounce_seconds",
                CM.get("wake_up.debounce_seconds", 0.8)
            ),
            input_stream=input_stream,
        )
        config_path = CM.get(
            "wake_up.picovoice.config_path",
            "")
        wake_path = self._resolve_path(config_path)
        self.__porcupine = pv.create(
            access_key=CM.get("wake_up.picovoice.api_key", ""),
            keyword_paths=[wake_path],
            sensitivities=[CM.get("wake_up.picovoice.sensitive", "")]
        )
        self.sample_rate = self.__porcupine.sample_rate
        self.frame_length = self.__porcupine.frame_length

    def _detect(self, pcm: bytes) -> Optional[str]:
        pcm_frame = struct.unpack("h" * self.frame_length, pcm)
        keyword_index = self.__porcupine.process(pcm_frame)
        if keyword_index >= 0:
            return f"picovoice:{keyword_index}"
        return None

    def _release(self):
        self.__porcupine.delete()


class OpenWakeWord(BaseWakeUp):
    def __init__(self, pa: pyaudio.PyAudio, cb, input_stream=None):
        super().__init__(
            pa,
            cb,
            debounce_seconds=CM.get(
                "wake_up.openwakeword.debounce_seconds",
                CM.get("wake_up.debounce_seconds", 1.0)
            ),
            input_stream=input_stream,
        )
        try:
            import numpy as np
            from openwakeword.model import Model
        except ImportError as exc:
            raise RuntimeError(
                "openwakeword backend selected, but the dependency is missing. "
                "Install it with `pip install openwakeword`."
            ) from exc

        self.__np = np
        self.sample_rate = CM.get("wake_up.openwakeword.sample_rate", 16000)
        frame_duration_ms = CM.get("wake_up.openwakeword.frame_duration_ms", 80)
        self.frame_length = int(self.sample_rate * frame_duration_ms / 1000)
        self.__threshold = CM.get("wake_up.openwakeword.threshold", 0.5)
        self.__thresholds = CM.get("wake_up.openwakeword.thresholds", {})
        inference_framework = CM.get("wake_up.openwakeword.inference_framework", "tflite")
        model_refs = CM.get(
            "wake_up.openwakeword.model_paths",
            CM.get("wake_up.openwakeword.models", ["hey jarvis"])
        )
        model_refs = self.__normalise_model_refs(model_refs)

        if CM.get("wake_up.openwakeword.download_models", False):
            self.__download_models(model_refs)

        self.__model = Model(
            wakeword_models=model_refs,
            inference_framework=inference_framework,
            enable_speex_noise_suppression=CM.get(
                "wake_up.openwakeword.enable_speex_noise_suppression",
                False
            ),
            vad_threshold=CM.get("wake_up.openwakeword.vad_threshold", 0)
        )

    def _detect(self, pcm: bytes) -> Optional[str]:
        frame = self.__np.frombuffer(pcm, dtype=self.__np.int16)
        predictions = self.__model.predict(frame)
        positives = [
            f"{label}={score:.2f}"
            for label, score in predictions.items()
            if score >= self.__threshold_for(label)
        ]
        # print(f"predictions: {predictions}")
        if positives:
            return ", ".join(positives)
        return None

    def __threshold_for(self, label: str) -> float:
        if isinstance(self.__thresholds, dict) and label in self.__thresholds:
            return float(self.__thresholds[label])
        return float(self.__threshold)

    def __normalise_model_refs(self, model_refs) -> List[str]:
        if model_refs is None:
            return []
        if isinstance(model_refs, str):
            model_refs = [model_refs]

        normalised = []
        for model_ref in model_refs:
            model_ref = str(model_ref)
            if self.__looks_like_path(model_ref):
                normalised.append(self._resolve_path(model_ref))
            else:
                normalised.append(model_ref)
        return normalised

    def __download_models(self, model_refs: Iterable[str]):
        try:
            from openwakeword import utils as openwakeword_utils
        except ImportError as exc:
            raise RuntimeError("openwakeword utils are unavailable.") from exc

        model_names = CM.get("wake_up.openwakeword.download_model_names", None)
        if model_names is None:
            model_names = [
                model_ref.replace(" ", "_")
                for model_ref in model_refs
                if not self.__looks_like_path(model_ref)
            ]
        openwakeword_utils.download_models(model_names=model_names)

    @staticmethod
    def __looks_like_path(model_ref: str) -> bool:
        return (
            os.sep in model_ref
            or (os.altsep is not None and os.altsep in model_ref)
            or Path(model_ref).suffix in {".onnx", ".tflite"}
        )


def create_wakeup(pa: pyaudio.PyAudio, cb, input_stream=None) -> BaseWakeUp:
    api_type = str(CM.get("wake_up.api_type", "picovoice")).strip().lower()
    if api_type in {"picovoice", "picovioce", "pico", "porcupine"}:
        return PicoWakeUp(pa, cb, input_stream=input_stream)
    if api_type in {"openwakeword", "open_wake_word", "oww"}:
        return OpenWakeWord(pa, cb, input_stream=input_stream)
    raise ValueError(f"Unsupported wake_up.api_type: {api_type}")
