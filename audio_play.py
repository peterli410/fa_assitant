from multiprocessing import Queue
import pyaudio
from config_manager import CM
import pickle
import numpy as np
import threading

class AudioPlay:
    def __init__(self, playQ:Queue, pa: pyaudio.PyAudio, emptyCb=None):
        self.__playQ = playQ
        self.__pa = pa
        self.__emptyCb = emptyCb
        self.__stream = self.__pa.open(format=pyaudio.paInt16,
                                       channels=CM.get('audio_play.channels', 1),
                                       rate=CM.get('audio_play.sample_rate', 24000),
                                       output=True)
        self.__activeEvent = threading.Event()
        self.__activeEvent.set()
        self.__playCompletedEvent = threading.Event()
        self.__playCompletedEvent.set()
        self.__isFirstPlay = False

    # def start(self):
    #     threading.Thread(target=self.__play_audio).start()

    def __play_audio(self):
        while self.__activeEvent.wait():
            if self.__playQ.empty() and self.__isFirstPlay:
                self.__emptyCb()
                continue
            audio_data = self.__playQ.get()
            if audio_data is None:
                continue
            self.__playCompletedEvent.clear()
            audio = pickle.loads(audio_data)
            #Support the type of data is numpy, so transfer numpy to audio raw data
            # raw_audio = audio.astype(np.int16).tobytes()
            self.__stream.write(audio)
            self.__isFirstPlay = True
            self.__playCompletedEvent.set()

    def play_audio_slice(self, audio_data):
        self.__stream.write(audio_data)

    def activate(self):
        self.__activeEvent.set()

    def deactivate(self):
        self.__activeEvent.clear()
        self.__playCompletedEvent.wait()

    def __del__(self):
        self.__stream.stop_stream()
        self.__stream.close()
        print("AudioPlay resources released")
    
    # def wait_play_completed(self):
    #     if self.__activeEvent.is_set():
    #         self.__playCompletedEvent.wait()