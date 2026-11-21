from threading import RLock
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage


class LangChainChatAgent:
    def __init__(self, model: Any, system_message: str, message_window_size: int = 10):
        self._model = model
        self._system_message = SystemMessage(content=system_message)
        self._message_window_size = max(0, message_window_size)
        self._history: list[BaseMessage] = []
        self._lock = RLock()

    def invoke(self, prompt: str) -> AIMessage:
        with self._lock:
            messages = [self._system_message, *self._history, HumanMessage(content=prompt)]
            response = self._model.invoke(messages)
            self._history.extend((messages[-1], response))
            self._trim_history()
            return response

    def add_message(self, message: BaseMessage) -> None:
        with self._lock:
            self._history.append(message)
            self._trim_history()

    def clear_memory(self) -> None:
        with self._lock:
            self._history.clear()

    def _trim_history(self) -> None:
        if self._message_window_size:
            self._history = self._history[-self._message_window_size:]
        else:
            self._history.clear()