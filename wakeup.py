import pyaudio
import pvporcupine as pv
import os
import struct
import threading

from const import ROOT_PATH
from config_manager import CM
from logger_output import logger

class PicoWakeUp:
    def __init__(self, pa:pyaudio.PyAudio, cb):
        wake_path = os.path.join(ROOT_PATH, '', CM.get('wake_up.config_path', 'black-eye_en_linux_v3_0_0.ppn'))
        self.__porcupine = pv.create(
            access_key=CM.get('wake_up.api_key', '<API_KEY>'),
            keyword_paths=[wake_path],
            sensitivities=[CM.get('wake_up.sensitive', 0.5)]
        )
        self.__stream = pa.open(
            rate=self.__porcupine.sample_rate,
            channels=1,
            format=pyaudio.paInt16,
            input=True,
            frames_per_buffer=self.__porcupine.frame_length
        )
        self.__cb = cb

    def __word_detect_task(self):
        while True:
            pcm = self.__stream.read(self.__porcupine.frame_length)
            pcm = struct.unpack("h" * self.__porcupine.frame_length, pcm)
            keyword_index = self.__porcupine.process(pcm)
            if keyword_index >= 0:
                logger.info('detected keyword')
                self.__cb()
    def start(self):
        threading.Thread(target=self.__word_detect_task, daemon=True).start()
