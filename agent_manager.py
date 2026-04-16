from communicate_channel import CommunicateServer
from base_proxy import BaseProxy
import threading
from multiprocessing import Queue
from text_to_speak import TextToSpeech
from audio_play import AudioPlay
from pyaudio import PyAudio
from speak_to_text import SpeechToText
from audio_record import AudioRecord
# from camel.models import ModelFactory
# from camel.types import ModelPlatformType
from config_manager import CM
from camel.agents import ChatAgent
from camel.messages import BaseMessage
from camel.types import OpenAIBackendRole
from wakeup import PicoWakeUp
from transitions import Machine, State
import utils
import json
from logger_output import AgentLogger
import os
from websockets.exceptions import ConnectionClosedError
from control_msg_const import ControlMsgConst
import speech_to_text_factory

class AgentManager:
    SYS_DESC_TEMPLATE = """
    You are a helpful assistant that manages multiple agents to perform various tasks.
    When you receive a message, according to your history memory, determine which agent is best suited to handle the request based on their self-introductions and capabilities.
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
                {'trigger':'reset', 'source':'Listening', 'dest':'Idle'}
    ]
    def __init__(self):
        self.__agents = []
        self.__agent_count = 0
        self.__communicate_channel_tid = CommunicateServer()
        self.__communicate_channel_tid.start(self.__msg_handler)
        self.__text2speach_queue = Queue()
        self.__audio_play_queue = Queue()
        self.__audio_record_queue = Queue()
        self.__speach2text_queue = Queue()
        self.__pa = PyAudio()
        self.__audio_play = AudioPlay(self.__audio_play_queue, self.__pa)
        # self.__audio_play.start()
        self.__text2speak = TextToSpeech(self.__audio_play_queue, self.__text2speach_queue, self.__audio_play, self.__play_empty_callback)
        self.__text2speak.start()
        self.__audio_record = AudioRecord(self.__audio_record_queue, self.__pa, self.__silent_callback, self.__no_voice_detect_callback)
        self.__audio_record.start()
        self.__speech_to_text = speech_to_text_factory.create_speech_to_text(self.__audio_record_queue, self.__speach2text_queue)
        self.__speech_to_text.start()
        self.__wakeup_obj = PicoWakeUp(self.__pa, self.__wakeup_check).start()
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

    def __update_sys_desc(self, msg:str):
        base_msg = BaseMessage.make_assistant_message(role_name="sys", content=msg)
        self.__chat_agent.update_memory(message = base_msg, role=OpenAIBackendRole.ASSISTANT)

    def __update_memory(self, name, message):
        msg = f"{name} says: {message}"
        base_msg = BaseMessage.make_user_message(role_name = name, content=msg)
        self.__chat_agent.update_memory(message = base_msg, role=OpenAIBackendRole.USER)

    def __msg_handler(self, websocket):
        for agent in self.__agents:
            if agent['websocket'] == websocket:
                AgentLogger.debug(f"Agent {agent['id']} reconnected.")
                break
        else:
            AgentLogger.debug("New agent connected.")
            self.__agent_count += 1
            agent = {'id': self.__agent_count, 'websocket': websocket}
            self.__agents.append(agent)
        try:
            for message in websocket:
                AgentLogger.debug(f"Received message from agent {agent['id']}: {message}")
                json_content = json.loads(message)
                if 'self_introduction' in json_content:
                    for agent in self.__agents:
                        if agent['websocket'] == websocket:
                            agent['self_introduction'] = json_content['self_introduction']
                            agent['name'] = json_content['name']
                            agent_desc = f"{{\"agent_id\": {agent['id']}, \"name\": {agent.get('name', 'N/A')}, \"self_introduction\": {agent.get('self_introduction', 'N/A')}}}"
                            self.__update_sys_desc(agent_desc)
                else:
                    # agent_desc = f"{{\"agent_id\": {agent['id']}, \"response\": {json_content['message']}}}"
                    # self.__update_sys_desc(agent_desc)
                    if 'message_list' not in json_content:
                        self.__update_memory(agent['name'], json_content['message'])
                        self.__text2speach_queue.put(utils.remove_non_printable(json_content['message']))
                    elif 'message_list' in json_content:
                        for item in json_content['message_list']:
                            self.__update_memory(agent['name'], item['message'])
                            self.__text2speach_queue.put(utils.remove_non_printable(item['message']))
                    if json_content['is_reminder_completed'] == True:
                        self.__is_last_session_end = True
                    elif json_content['is_reminder_completed'] == False:
                        self.__is_last_session_end = False
                    if self.state != 'Speaking':
                        self.start_speaking()

        except ConnectionClosedError as e:
            AgentLogger.debug(f"连接异常关闭 (状态码: {e.code}): {e.reason}")
            #delete the agent from self.__agents
            self.__agents = [agent for agent in self.__agents if agent['websocket'] != websocket]

        # 1006 通常表示客户端异常断开
        except Exception as e:
            AgentLogger.debug(f"Exception on {e}")
            self.__agents = [agent for agent in self.__agents if agent['websocket'] != websocket]
        AgentLogger.debug(f"Exit __msg_handler")

    def __process_msg_from_user(self):
        USER_MSG_TEMPLATE:str = """
        You have received a new message from the user:
        "{message}"
        Determine which agent is best suited to handle this request based on their self-introductions and capabilities.
        Always respond in the following format:
        ```json
        {{
            "agent_id": <agent_id>
        }}
        ```
        """
        while True:
            msg = self.__speach2text_queue.get()
            if msg is not None and msg != "":
                AgentLogger.debug(f"Received user message: {msg}")
                try:
                    response = self.__chat_agent.step(USER_MSG_TEMPLATE.format(message=msg))
                except Exception as e:
                    AgentLogger.error(f"Error processing user message: {e}")
                    USER_MSG_ERR="""
                    Please express "{msg}" with friendly tone in user's language, and output in JSON format.
                    ```json
                    {{
                       "response_to_user":<result in user's language>
                    }}
                    ```
                    """
                    #May be a problem of latest user message
                    self.__clear_latest_agent_memory()
                    response = self.__chat_agent.step(USER_MSG_ERR.format(msg=ControlMsgConst.USER_MSG_NOT_CLEAR))
                    json_content = utils.extract_json_from_response(response.msg.content)
                    AgentLogger.debug(f"Extracted JSON: {json_content}")
                    json_obj = json.loads(json_content)
                    self.__text2speach_queue.put(json_obj.get("response_to_user", ""))
                    self.start_speaking()
                    continue
                # Extract JSON from response
                json_content = utils.extract_json_from_response(response.msg.content)
                # Here you would typically parse the JSON and route the message to the appropriate agent
                AgentLogger.debug(f"Extracted JSON: {json_content}")
                result_obj = json.loads(json_content)

                agent_id = result_obj.get("agent_id")
                try:
                    for agent in self.__agents:
                        if agent['id'] == agent_id:
                            agent['websocket'].send(json.dumps({'user_message': msg}, ensure_ascii=False))
                            if self.state != 'Processing':
                                self.process()
                                break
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
        self.__audio_play.deactivate()
        self.__audio_record.deactivate()
        self.__text2speak.deactivate()
        # self.__audio_record.wait_record_completed()
        # self.__audio_play.wait_play_completed()
        prompt_voice_path = os.path.join(CM.get("raw_voice.file_path"), 'voice_prompt.wav')
        utils.play_wav(prompt_voice_path)
        self.wake_up()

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
        self.__audio_play.deactivate()
        self.__audio_record.deactivate()
        self.__text2speak.deactivate()
        voice_path = os.path.join(CM.get("raw_voice.file_path"), 'under_handling.wav')
        utils.play_wav(voice_path)

    def start(self):
        self.__process_msg_from_user()

agentMgr = AgentManager()
agentMgr.start()
