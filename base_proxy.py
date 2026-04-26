from abc import ABC, abstractmethod
from typing import Any
from config_manager import CM
from communicate_channel import CommunicateClient
# from camel.models import ModelFactory
# from camel.types import ModelPlatformType
import json

class BaseProxy(ABC):

    # llam_model = ModelFactory.create(
    #         model_platform=ModelPlatformType.OLLAMA,
    #         model_type=CM.get("ollama.model_type", "qwen3:1.7b"),
    #         model_config_dict={"temperature": CM.get("ollama.model_temperature", 0.4)},
    # )

    # llam_model = CM.create_model(
    # )

    def __init__(self):
        self.__communicate_handler = CommunicateClient(self._handle_recv_msg)
        self.init(CM.create_model())

    @abstractmethod
    def init(self, model: Any = None):
        pass

    def register(self, self_introduction: str, name: str):
        msg = {}
        msg['self_introduction'] = self_introduction
        msg['name'] = name
        json_str = json.dumps(msg, ensure_ascii=False)
        self.__communicate_handler.send(json_str)

    def send_message(
        self,
        message: str | list,
        is_reminder_completed: bool = False,
        play_attention_chime: bool = False,
        conversation_state: str | None = None,
    ):
        if isinstance(message, str):
            msg = {}
            msg['message'] = message
            msg['is_reminder_completed'] = is_reminder_completed
            msg['play_attention_chime'] = play_attention_chime
            if conversation_state is not None:
                msg['conversation_state'] = conversation_state
            self.__communicate_handler.send(json.dumps(msg, ensure_ascii=False))
        elif isinstance(message, list):
            msg_list = []
            for item in message:
                msg_list.append({'message': item})
            msg = {}
            msg['message_list'] = msg_list
            msg['is_reminder_completed'] = is_reminder_completed
            msg['play_attention_chime'] = play_attention_chime
            if conversation_state is not None:
                msg['conversation_state'] = conversation_state
            self.__communicate_handler.send(json.dumps(msg, ensure_ascii=False))

    @abstractmethod
    def _handle_recv_msg(self, data: str):
        pass
