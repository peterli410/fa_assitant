from config_manager import CM
from whisper_speak_to_text import WhisperSpeechToText
from funasr_speak_to_text import FunASRSpeechToText
from logger_output import AgentLogger

MODEL_MAP = {
    "whisper": WhisperSpeechToText,
    "funASR": FunASRSpeechToText,
    # Add more models here as needed
}

def create_speech_to_text(audio_queue, text_queue, empty_callback=None):
    config = CM.get("speak_to_text")
    model_type = config.get("type", "whisper")  # Default to whisper if not set
    model_class = MODEL_MAP.get(model_type)
    if not model_class:
        AgentLogger.error(f"Unknown speech-to-text model type: {model_type}")
        raise ValueError(f"Unknown speech-to-text model type: {model_type}")
    return model_class(audio_queue, text_queue, empty_callback)
