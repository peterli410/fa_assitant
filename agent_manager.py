import time
import os
os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"

# os.environ["ALSA_OUTPUT_PCM"]="respeaker_play"
# os.environ["ALSA_INPUT_PCM"]="respeaker_cap"
os.environ["PA_HOSTAPI_ORDER"]="alsa,jack,oss"
os.environ["PA_ALSA_PLUGHW"]="1"

from wakeup_by_button import create_wakeup_by_button
from communicate_channel import CommunicateServer
from base_proxy import BaseProxy
import threading
from multiprocessing import Queue
from text_to_speak import TextToSpeech
from audio_play import AudioPlay
import pyaudio
from pyaudio import PyAudio
from speak_to_text import SpeechToText
from audio_record import AudioRecord
# from camel.models import ModelFactory
# from camel.types import ModelPlatformType
from config_manager import CM
from camel.agents import ChatAgent
from camel.messages import BaseMessage
from camel.types import OpenAIBackendRole
from wakeup import create_wakeup
# from shared_audio_stream import SharedAudioDistributor
from transitions import Machine, State
import utils
import json
from logger_output import AgentLogger
import os
from websockets.exceptions import ConnectionClosedError
from control_msg_const import ControlMsgConst
import speech_to_text_factory
import time

class AgentManager:
    SYS_DESC_TEMPLATE = """
    You are AgentManager, the router and help layer for a multi-agent assistant.
    Route user tasks to the best online specialist using recent dialogue, each agent's self-introduction, and the user's latest intent.
    Each agent has a stable `agent_id`, but its availability may change.
    Only route to agents whose status is `online`; if the best agent is offline, choose another suitable online agent if possible.
    Treat `MemoryAgent`, `ReminderAgent`, and `TalkAgent` as assistant-side specialists, not as users.
    Users may switch tasks at any time, even if a previous specialist conversation is not finished.
    Use recent conversation context to resolve references like "that one", "yes", or "do it", but do not assume the message belongs to the same agent unless the meaning supports that.
    Specialist responsibilities:
    - `ReminderAgent`: create, list, delete, confirm, cancel, and acknowledge reminders, alarms, schedules, and time-based tasks.
    - `MemoryAgent`: save, retrieve, list, update, and delete local saved personal memories, such as stored phone numbers, addresses, preferences, and notes.
    - `TalkAgent`: general chat, public knowledge, writing, weather, latest news, current events, internet/realtime information, and model/web answers.
    Route public knowledge to `TalkAgent`; route saved/local personal memory to `MemoryAgent`.
    Global reset detection:
    - A reset command means the user wants to stop the current conversation, stop speaking, reset all agents, close the machine, be quiet, cancel everything, or return the assistant to idle.
    - Do not treat ordinary content mentions as reset commands, such as "how do I reset a phone?".
    - Do not treat cancelling only a specific reminder, memory, or task as a global reset.
    Help handling:
    - A help request asks about abilities, responsibilities, commands, usage, or what the assistant can do.
    - Help responses must be concise, in the user's language, and explain the three specialists plus reset/idle commands.
    - If the user's request is unclear, briefly say that first, then provide help.
    """
    __states = [
            State(name = 'Idle', on_enter=['on_enter_idle']),
            State(name = 'Speaking', on_enter=['on_enter_speaking']),
            State(name = 'Listening', on_enter=['on_enter_listening']),
            State(name = 'Processing', on_enter=['on_enter_processing'])
    ]
    __transitions = [
                {'trigger': 'wake_up', 'source': 'Idle', 'dest': 'Listening'},
                {'trigger': 'wake_up', 'source': 'Listening', 'dest': 'Listening'},
                {'trigger': 'start_listening', 'source': 'Idle', 'dest': 'Listening'},
                {'trigger': 'start_listening', 'source': 'Listening', 'dest': 'Listening'},
                {'trigger': 'start_speaking', 'source': 'Idle', 'dest': 'Speaking'},
                {'trigger': 'start_speaking', 'source': 'Listening', 'dest': 'Speaking'},
                {'trigger': 'wake_up', 'source': 'Speaking', 'dest': 'Listening'},
                {'trigger': 'start_listening', 'source': 'Speaking', 'dest': 'Listening'},
                {'trigger': 'timeout', 'source':'Listening', 'dest':'Idle'},
                {'trigger': 'process', 'source': ['Listening', 'Speaking', 'Idle'], 'dest': 'Processing'},
                {'trigger': 'start_listening', 'source': 'Processing', 'dest': 'Listening'},
                {'trigger': 'start_speaking', 'source': 'Processing', 'dest': 'Speaking'},
                {'trigger': 'reset', 'source': 'Processing', 'dest': 'Idle'},
                {'trigger': 'timeout', 'source': 'Processing', 'dest': 'Idle'},
                {'trigger': 'wake_up', 'source': 'Processing', 'dest': 'Listening'},
                {'trigger': 'reset', 'source': 'Speaking', 'dest': 'Idle'},
                {'trigger': 'reset', 'source': 'Idle', 'dest': 'Idle'},
                {'trigger':'reset', 'source':'Listening', 'dest':'Idle'}
    ]
    def __init__(self):
        self.__agents = []
        self.__agent_count = 0
        self.__last_routed_agent_id = None
        self.__last_agent_response = ""
        self.__active_agent_id = None
        self.__active_agent_open = False
        self.__recent_dialogue = []
        self.__communicate_channel_tid = CommunicateServer()
        self.__communicate_channel_tid.start(self.__msg_handler)
        self.__text2speach_queue = Queue()
        self.__audio_play_queue = Queue()
        self.__audio_record_queue = Queue()
        self.__speach2text_queue = Queue()
        self.__pa = PyAudio()
        shared_sample_rate = CM.get("audio_record.sample_rate")
        shared_chunk_size = int(shared_sample_rate * CM.get("audio_record.chunk_duration_ms") / 1000)
        # self.__shared_audio = SharedAudioDistributor(
        #     self.__pa,
        #     rate=shared_sample_rate,
        #     channels=CM.get("audio_record.channels"),
        #     frames_per_buffer=shared_chunk_size,
        #     sample_format=pyaudio.paInt16,
        # ).start()
        # audio_record_reader = self.__shared_audio.create_reader(
        #     max_buffer_seconds=CM.get("audio_record.shared_buffer_seconds", 8.0)
        # )
        # wakeup_reader = self.__shared_audio.create_reader(
        #     max_buffer_seconds=CM.get("wake_up.shared_buffer_seconds", 30.0)
        # )
        self.__audio_play = AudioPlay(self.__audio_play_queue, self.__pa, self.__play_empty_callback)
        # self.__audio_play.start()
        self.__text2speak = TextToSpeech(self.__audio_play_queue, self.__text2speach_queue, self.__audio_play)
        self.__text2speak.start()
        self.__audio_record = AudioRecord(self.__audio_record_queue, self.__pa, self.__silent_callback, self.__no_voice_detect_callback)
        self.__audio_record.start()
        self.__speech_to_text = speech_to_text_factory.create_speech_to_text(
            self.__audio_record_queue,
            self.__speach2text_queue,
            self.__speech_to_text_empty_callback,
        )
        self.__speech_to_text.start()
        if CM.get("wake_up.wakeup_by_button", False):
            self.__wakeup_obj = create_wakeup_by_button(self.__wakeup_check)
        else:
            self.__wakeup_obj = create_wakeup(self.__pa, self.__wakeup_check)
        self.__wakeup_obj.start()
        self.__machine = Machine(model=self, states=self.__states, transitions=self.__transitions, initial='Idle')
        self.__timer = None
        self.__is_last_session_end = False

        # llam_model = ModelFactory.create(
        #     model_platform=ModelPlatformType.OLLAMA,
        #     model_type=CM.get("ollama.model_type", "qwen3:1.7b"),
        #     model_config_dict={"temperature": CM.get("ollama.model_temperature", 0.4)})

        # llam_model = ModelFactory.create(
        #     model_platform=ModelPlatformType.AZURE,
        #     model_type=CM.get("azure.model_type", ""),
        #     api_version=CM.get("azure.api_version", "2024-06-01"),
        #     api_key=CM.get("azure.api_key", ""),
        #     url=CM.get("azure.url", ""),
        #     azure_deployment_name=CM.get("azure.azure_deployment_name", ""),
        #     model_config_dict={"temperature": CM.get("azure.model_temperature", 0.4)},
        # )
        self.__chat_agent = ChatAgent(
            system_message=self.SYS_DESC_TEMPLATE,
            message_window_size=10,
            model=CM.create_model(),
            token_limit=8192, #change base on your input size
        )
        AgentLogger.debug("AgentManager initialized.")

    def __find_agent_by_websocket(self, websocket):
        for agent in self.__agents:
            if agent.get('websocket') == websocket:
                return agent
        return None

    def __find_agent_by_name(self, name: str):
        for agent in self.__agents:
            if agent.get('name') == name:
                return agent
        return None

    def __build_agent_registry_desc(self) -> str:
        agent_desc_list = []
        for agent in sorted(self.__agents, key=lambda item: item['id']):
            agent_desc_list.append(
                json.dumps(
                    {
                        "agent_id": agent["id"],
                        "name": agent.get("name", "N/A"),
                        "self_introduction": agent.get("self_introduction", "N/A"),
                        "status": agent.get("status", "offline"),
                    },
                    ensure_ascii=False,
                )
            )
        return self.SYS_DESC_TEMPLATE + "\nAvailable agent registry:\n" + "\n".join(agent_desc_list)

    def __clear_latest_agent_memory(self):
        agent_memory = self.__chat_agent.memory
        m_records = agent_memory.retrieve()
        # Clear the latest memory record
        if m_records:
            #Delete the latest record, then assign the rest ones to new_records
            new_records = m_records[:-1]
            #Extract memory_record from each item of new_records, then save into new_records
            new_records = [record.memory_record for record in new_records]
            agent_memory.clear()
            agent_memory.write_records(new_records)

    def __clear_non_system_agent_memory(self):
        agent_memory = self.__chat_agent.memory
        m_records = agent_memory.retrieve()
        if not m_records:
            return

        system_records = [
            record.memory_record
            for record in m_records
            if record.memory_record.role_at_backend == OpenAIBackendRole.SYSTEM
        ]

        agent_memory.clear()
        if system_records:
            agent_memory.write_records(system_records)

    def __refresh_agent_registry(self):
        self.__chat_agent.update_system_message(self.__build_agent_registry_desc(), reset_memory=True)

    def __find_agent_by_id(self, agent_id: int):
        for agent in self.__agents:
            if agent.get("id") == agent_id:
                return agent
        return None

    def __find_online_agent_by_name(self, name: str):
        for agent in self.__agents:
            if (
                agent.get("name") == name
                and agent.get("status") == "online"
                and agent.get("websocket") is not None
            ):
                return agent
        return None

    def __update_agent_memory(self, name, message):
        msg = f"{name}: {message}"
        base_msg = BaseMessage.make_assistant_message(role_name=name, content=msg)
        self.__chat_agent.update_memory(message=base_msg, role=OpenAIBackendRole.ASSISTANT)

    def __append_recent_dialogue(self, role: str, speaker: str, content: str):
        turn = {
            "role": role,
            "speaker": speaker,
            "content": content,
        }
        self.__recent_dialogue.append(turn)
        self.__recent_dialogue = self.__recent_dialogue[-8:]

    def __format_recent_dialogue(self) -> str:
        if not self.__recent_dialogue:
            return "No recent dialogue."
        lines = []
        for turn in self.__recent_dialogue[-8:]:
            lines.append(
                json.dumps(
                    {
                        "role": turn["role"],
                        "speaker": turn["speaker"],
                        "content": turn["content"],
                    },
                    ensure_ascii=False,
                )
            )
        return "\n".join(lines)

    def __get_last_agent_context(self) -> str:
        if self.__last_routed_agent_id is None:
            return "No agent is currently handling an open thread."
        agent = self.__find_agent_by_id(self.__last_routed_agent_id)
        if agent is None:
            return "No agent is currently handling an open thread."
        return json.dumps(
            {
                "agent_id": agent.get("id"),
                "name": agent.get("name", "N/A"),
                "status": agent.get("status", "offline"),
                "last_agent_response": self.__last_agent_response or "",
            },
            ensure_ascii=False,
        )

    def __get_active_agent_context(self) -> str:
        if self.__active_agent_id is None or not self.__active_agent_open:
            return "No agent currently has an open user-facing thread."
        agent = self.__find_agent_by_id(self.__active_agent_id)
        if agent is None:
            return "No agent currently has an open user-facing thread."
        return json.dumps(
            {
                "agent_id": agent.get("id"),
                "name": agent.get("name", "N/A"),
                "status": agent.get("status", "offline"),
                "self_introduction": agent.get("self_introduction", "N/A"),
                "last_agent_response": self.__last_agent_response or "",
            },
            ensure_ascii=False,
        )

    def __update_active_thread(self, agent_id: int, conversation_state: str | None):
        if conversation_state == "open":
            self.__active_agent_id = agent_id
            self.__active_agent_open = True
        elif conversation_state == "closed":
            self.__clear_non_system_agent_memory()
            if self.__active_agent_id == agent_id:
                self.__active_agent_id = None
                self.__active_agent_open = False

    def __format_agent_status_for_help(self) -> str:
        agents = []
        for agent in sorted(self.__agents, key=lambda item: item.get("id", 0)):
            agents.append(
                {
                    "name": agent.get("name", "N/A"),
                    "status": agent.get("status", "offline"),
                    "self_introduction": agent.get("self_introduction", "N/A"),
                }
            )
        return json.dumps({"items": agents}, ensure_ascii=False, indent=2)

    def __send_manager_message(self, user_message: str, message: str):
        self.__append_recent_dialogue("user", "user", user_message)
        self.__append_recent_dialogue("assistant", "AgentManager", message)
        self.__last_routed_agent_id = None
        self.__last_agent_response = message
        self.__active_agent_id = None
        self.__active_agent_open = False
        self.__is_last_session_end = True
        self.__text2speach_queue.put(utils.prepare_text_for_tts(message))
        if self.state != 'Speaking':
            self.start_speaking()

    def __send_help_description(self, user_message: str, unclear: bool = False, help_message: str | None = None):
        if help_message:
            self.__send_manager_message(user_message, help_message)
            return

        HELP_DESCRIPTION_TEMPLATE = """
        The user said:
        "{message}"

        The user's request was unclear: {unclear}

        Available specialist agents:
        {agent_registry}

        Write the help response using the help rules in your system instructions.
        ```json
        {{"response_to_user": "<help description>"}}
        ```
        """
        fallback = (
            "I can help with reminders, saved memories, and general chat. "
            "ReminderAgent handles time-based reminders. MemoryAgent handles local saved personal memories. "
            "TalkAgent handles public knowledge, writing, weather, news, and internet information. "
            "You can also say reset, close the machine, or shut up to return the system to idle."
        )
        try:
            response = self.__chat_agent.step(
                HELP_DESCRIPTION_TEMPLATE.format(
                    message=user_message,
                    unclear=str(unclear).lower(),
                    agent_registry=self.__format_agent_status_for_help(),
                )
            )
            json_content = utils.extract_json_from_response(response.msg.content)
            AgentLogger.debug(f"Extracted help description JSON: {json_content}")
            result_obj = json.loads(json_content)
            help_message = str(result_obj.get("response_to_user", "")).strip() or fallback
        except Exception as e:
            AgentLogger.error(f"Failed to generate help description: {e}")
            help_message = fallback

        self.__send_manager_message(user_message, help_message)

    def __broadcast_control_command(self, command: str):
        for agent in self.__agents:
            websocket = agent.get("websocket")
            if agent.get("status") != "online" or websocket is None:
                continue
            try:
                websocket.send(json.dumps({"control_command": command}, ensure_ascii=False))
            except Exception as e:
                AgentLogger.error(f"Failed to send control command to {agent.get('name', 'N/A')}: {e}")

    def __clear_text_to_speech_queue(self):
        while not self.__text2speach_queue.empty():
            try:
                self.__text2speach_queue.get_nowait()
            except Exception:
                break

    def __handle_global_reset_command(self, message: str):
        AgentLogger.debug(f"Received global reset command: {message}")
        self.__broadcast_control_command(ControlMsgConst.RESET_AGENTS)
        self.__active_agent_id = None
        self.__active_agent_open = False
        self.__last_routed_agent_id = None
        self.__last_agent_response = ""
        self.__recent_dialogue = []
        self.__is_last_session_end = True
        # self.__text2speak.interrupt()
        self.__clear_text_to_speech_queue()
        self.__chat_agent.clear_memory()
        self.__refresh_agent_registry()
        system_reset_path = os.path.join(CM.get("raw_voice.file_path"), 'system_reset.wav')
        utils.play_wav(system_reset_path)

        if self.state != "Idle":
            try:
                self.reset()
            except Exception as e:
                AgentLogger.error(f"Failed to reset AgentManager state: {e}")

    def __msg_handler(self, websocket):
        agent = self.__find_agent_by_websocket(websocket)
        if agent is not None:
            agent['status'] = 'online'
            AgentLogger.debug(f"Agent {agent['id']} reconnected on existing websocket.")
            self.__refresh_agent_registry()
        else:
            AgentLogger.debug("New websocket connected, waiting for agent registration.")
        try:
            for message in websocket:
                AgentLogger.debug(f"Received agent message: {message}")
                json_content = json.loads(message)
                if 'self_introduction' in json_content:
                    agent_name = json_content.get('name')
                    agent_intro = json_content.get('self_introduction')
                    existing_agent = self.__find_agent_by_name(agent_name)
                    if existing_agent is not None:
                        existing_agent['websocket'] = websocket
                        existing_agent['self_introduction'] = agent_intro
                        existing_agent['name'] = agent_name
                        existing_agent['status'] = 'online'
                        agent = existing_agent
                        AgentLogger.debug(f"Agent {agent['id']} ({agent_name}) is back online.")
                    else:
                        self.__agent_count += 1
                        agent = {
                            'id': self.__agent_count,
                            'websocket': websocket,
                            'self_introduction': agent_intro,
                            'name': agent_name,
                            'status': 'online',
                        }
                        self.__agents.append(agent)
                        AgentLogger.debug(f"Registered new agent {agent['id']} ({agent_name}).")
                    self.__refresh_agent_registry()
                else:
                    if agent is None:
                        AgentLogger.error("Received non-registration message from unknown agent websocket.")
                        continue
                    # agent_desc = f"{{\"agent_id\": {agent['id']}, \"response\": {json_content['message']}}}"
                    # self.__update_sys_desc(agent_desc)
                    play_attention_chime = json_content.get('play_attention_chime', False)
                    if play_attention_chime:
                        chime_path = os.path.join(
                            CM.get("raw_voice.file_path"),
                            CM.get("reminder_audio.attention_chime", "voice_prompt.wav"),
                        )
                        utils.play_wav(chime_path, 1)
                    conversation_state = json_content.get('conversation_state')
                    if 'message_list' not in json_content:
                        self.__update_agent_memory(agent['name'], json_content['message'])
                        self.__append_recent_dialogue("assistant", agent['name'], json_content['message'])
                        self.__last_routed_agent_id = agent['id']
                        self.__last_agent_response = json_content['message']
                        self.__update_active_thread(agent['id'], conversation_state)
                        text = utils.prepare_text_for_tts(json_content['message'])
                        print(f"Prepared text for TTS: {text}")
                        self.__text2speach_queue.put(text)
                    elif 'message_list' in json_content:
                        combined_messages = []
                        for item in json_content['message_list']:
                            self.__update_agent_memory(agent['name'], item['message'])
                            self.__append_recent_dialogue("assistant", agent['name'], item['message'])
                            combined_messages.append(item['message'])
                            text = utils.prepare_text_for_tts(item['message'])
                            print(f"Prepared text for TTS: {text}")
                            self.__text2speach_queue.put(text)
                        self.__last_routed_agent_id = agent['id']
                        self.__last_agent_response = "\n".join(combined_messages)
                        self.__update_active_thread(agent['id'], conversation_state)
                    if json_content['is_reminder_completed'] == True or conversation_state == 'closed':
                        self.__is_last_session_end = True
                    elif json_content['is_reminder_completed'] == False:
                        self.__is_last_session_end = False
                    if self.state != 'Speaking':
                        self.start_speaking()

        except ConnectionClosedError as e:
            AgentLogger.debug(f"连接异常关闭 (状态码: {e.code}): {e.reason}")
            agent = self.__find_agent_by_websocket(websocket)
            if agent is not None:
                agent['websocket'] = None
                agent['status'] = 'offline'
                AgentLogger.debug(f"Agent {agent['id']} ({agent.get('name', 'N/A')}) went offline.")
                self.__refresh_agent_registry()

        # 1006 通常表示客户端异常断开
        except Exception as e:
            AgentLogger.debug(f"Exception on {e}")
            agent = self.__find_agent_by_websocket(websocket)
            if agent is not None:
                agent['websocket'] = None
                agent['status'] = 'offline'
                AgentLogger.debug(f"Agent {agent['id']} ({agent.get('name', 'N/A')}) went offline because of exception.")
                self.__refresh_agent_registry()
        AgentLogger.debug(f"Exit __msg_handler")

    def __process_msg_from_user(self):
        USER_MSG_TEMPLATE:str = """
        You are the router for a multi-agent assistant system.
        A new user message arrived:
        "{message}"

        Task:
        Decide one action using your system instructions:
        - `reset` for global reset/idle/silence commands.
        - `help` for ability/responsibility/usage questions; include concise help in `response_to_user`.
        - `unclear` if it cannot be routed; include concise help in `response_to_user`.
        - `route` for normal tasks; choose one online `agent_id`.
        Use recent dialogue and the open-thread hint as context, but let clear new intent switch agents.

        Always respond in the following format:
        ```json
        {{
            "action": "<route|reset|help|unclear>",
            "agent_id": <agent_id if action is route, otherwise null>,
            "response_to_user": "<help text if action is help or unclear, otherwise empty>"
        }}
        ```
        """
        while True:
            msg = self.__speach2text_queue.get()
            if msg is not None and msg != "":
                AgentLogger.debug(f"Received user message: {msg}")
                try:
                    response = self.__chat_agent.step(
                        USER_MSG_TEMPLATE.format(
                            message=msg,
                            recent_dialogue=self.__format_recent_dialogue(),
                            open_thread_hint=self.__get_active_agent_context(),
                        )
                    )
                except Exception as e:
                    AgentLogger.error(f"Error processing user message: {e}")
                    self.__clear_latest_agent_memory()
                    self.__send_help_description(msg, unclear=True)
                    continue
                # Extract JSON from response
                json_content = utils.extract_json_from_response(response.msg.content)
                # Here you would typically parse the JSON and route the message to the appropriate agent
                AgentLogger.debug(f"Extracted JSON: {json_content}")
                try:
                    result_obj = json.loads(json_content)
                except Exception as e:
                    AgentLogger.error(f"Failed to parse routing result: {e}")
                    self.__clear_latest_agent_memory()
                    self.__send_help_description(msg, unclear=True)
                    continue

                action = str(result_obj.get("action", "route")).strip().lower()
                if action == "reset":
                    self.__handle_global_reset_command(msg)
                    continue
                if action in {"help", "unclear"}:
                    self.__clear_latest_agent_memory()
                    self.__send_help_description(
                        msg,
                        unclear=action == "unclear",
                        help_message=str(result_obj.get("response_to_user", "")).strip(),
                    )
                    continue

                agent_id = result_obj.get("agent_id")
                if agent_id is None:
                    AgentLogger.error("Router did not return an agent_id.")
                    self.__send_help_description(msg, unclear=True)
                    continue
                try:
                    for agent in self.__agents:
                        if agent['id'] == agent_id and agent.get('status') == 'online' and agent.get('websocket') is not None:
                            self.__append_recent_dialogue("user", "user", msg)
                            agent['websocket'].send(json.dumps({'user_message': msg}, ensure_ascii=False))
                            self.__last_routed_agent_id = agent_id
                            if self.state != 'Processing':
                                self.process()
                            break
                    else:
                        AgentLogger.error(f"Selected agent {agent_id} is offline or unavailable.")
                        offline_msg = """
                        The user said: "{msg}"
                        Explain briefly in the user's language that the right agent is currently offline and ask them to try again later.
                        Output in JSON format:
                        ```json
                        {{
                           "response_to_user": "<message in user's language>"
                        }}
                        ```
                        """
                        response = self.__chat_agent.step(offline_msg.format(msg=msg))
                        json_content = utils.extract_json_from_response(response.msg.content)
                        json_obj = json.loads(json_content)
                        self.__text2speach_queue.put(utils.prepare_text_for_tts(json_obj.get("response_to_user", "")))
                        self.start_speaking()
                except Exception as e:
                    AgentLogger.error(f"Error processing user message: {e}")

    def register_agent(self, agent: BaseProxy):
        """Register a new agent with a unique identifier."""
        agent_id = self.__agent_count
        self.__agent_count += 1
        if agent_id in self.__agents:
            raise ValueError(f"Agent with ID {agent_id} is already registered.")
        self.__agents[agent_id] = agent

    def list_agents(self):
        """List all registered agents."""
        return list(self.__agents.keys())

    def __wakeup_check(self):
        #play a wakeup sound
        # self.__audio_play.deactivate()
        self.__audio_record.deactivate()
        self.__text2speak.deactivate()
        # self.__audio_record.wait_record_completed()
        # self.__audio_play.wait_play_completed()
        prompt_voice_path = os.path.join(CM.get("raw_voice.file_path"), 'voice_prompt.wav')
        self.__is_last_session_end = False
        utils.play_wav(prompt_voice_path)
        time.sleep(1.5)  # Wait for the prompt to finish playing
        AgentLogger.debug("audio prompt playback completed")
        # self.wake_up()

    def __reset_timer(self, timeout:int=60):
        if self.__timer is not None:
            self.__timer.cancel()
            self.__timer = None
        self.__timer = threading.Timer(timeout, self.__timeout_callback)
        self.__timer.start()

    def __stop_timer(self):
        if self.__timer is not None:
            self.__timer.cancel()
            self.__timer = None

    def __silent_callback(self):
        AgentLogger.debug("Silence detected in AgentManager.")
        # self.__reset_timer()

    def __speech_to_text_empty_callback(self):
        AgentLogger.debug("Speech-to-text result is empty.")
        voice_prompt_path = os.path.join(CM.get("raw_voice.file_path"), 'unclear_user_words.wav')
        utils.play_wav(voice_prompt_path)
        self.__is_last_session_end = True
        self.reset()

    def __no_voice_detect_callback(self, count):
        AgentLogger.debug(f"No voice detected for {count} times.")
        if count >= CM.get("audio_record.no_voice_reminder_times"):
            self.reset()

    def __voice_detect_callback(self):
        AgentLogger.debug("Voice detected.")
        self.__stop_timer()

    def __timeout_callback(self):
        AgentLogger.debug("Timer timed out.")
        self.timeout()

    def __play_empty_callback(self):
        AgentLogger.debug("Audio play queue is empty, stopping speaking.")
        if self.__is_last_session_end:
            self.reset()
        else:
            self.start_listening()

    def on_enter_idle(self):
        AgentLogger.debug("Entering Idle state")
        # self.__audio_play.deactivate()
        self.__audio_record.deactivate()
        self.__text2speak.deactivate()
        self.__stop_timer()

    def on_enter_listening(self):
        AgentLogger.debug("Entering Listening state")
        # self.__audio_play.deactivate()
        self.__text2speak.deactivate()
        self.__audio_record.activate()
        self.__stop_timer()

    def on_enter_speaking(self):
        AgentLogger.debug("Entering Speaking state")
        self.__audio_record.deactivate()
        self.__text2speak.activate()
        self.__stop_timer()

    def on_enter_processing(self):
        AgentLogger.debug("Entering Processing state")
        self.__reset_timer(120)
        # self.__audio_play.deactivate()
        self.__audio_record.deactivate()
        self.__text2speak.deactivate()
        voice_path = os.path.join(CM.get("raw_voice.file_path"), 'under_handling.wav')
        utils.play_wav(voice_path,1)

    def start(self):
        self.__process_msg_from_user()

agentMgr = AgentManager()
agentMgr.start()
