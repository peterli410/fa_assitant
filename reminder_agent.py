from base_proxy import BaseProxy
from typing import Any
from camel.agents import ChatAgent
from camel.types import OpenAIBackendRole
from camel.messages import BaseMessage
from config_manager import CM
import utils
from transitions import Machine, State
import queue
from logger_output import AgentLogger
import threading
from apscheduler.schedulers.blocking import BlockingScheduler
import json
from datetime import datetime
import time
import logging
import re
from control_msg_const import ControlMsgConst
from reminder_agent_prompts import (
    ACTIVE_REMINDER_ABSTRACT_TEMPLATE,
    ACTIVE_REMINDER_CLOSED_TEMPLATE,
    ACTION_TYPE_TEMPLATES,
    DELETE_REMINDER_TEMPLATE,
    DUPLICATE_REMINDER_TEMPLATE,
    LIST_REMINDERS_TEMPLATE,
    ONE_SHOT_TEMPLATES,
    RECURRING_DETAIL_SPECS,
    RECURRING_DETAIL_TEMPLATE,
    RECURRING_TYPE_TEMPLATES,
    REMINDER_CONFIRM_TEMPLATES,
    REMINDER_TYPE_TEMPLATES,
    SYS_DESC,
    UPDATE_REMINDER_TEMPLATE,
    USER_LANGUAGE_RULE,
    USER_ACK_CHECKING_TEMPLATE,
)

class ReminderAgent(BaseProxy):
    __states = [
            State(name='Idle', on_enter=['on_enter_Idle']),
            State(name='Action_Type_Deciding', on_enter=['on_enter_Action_Type_Deciding']),
            State(name='Action_Type_Waiting', on_enter=['on_enter_Action_Type_Waiting']),
            State(name='Action_Reminder_Deleting', on_enter=['on_enter_Action_Reminder_Deleting']),
            State(name='Action_Reminder_List', on_enter=['on_enter_Action_Reminder_List']),
            State(name='Action_Reminder_Updating', on_enter=['on_enter_Action_Reminder_Updating']),
            State(name='Type_Deciding', on_enter=['on_enter_Type_Deciding']),
            State(name='Type_Waiting', on_enter=['on_enter_Type_Waiting']),
            State(name='One_Shot_Type_Deciding', on_enter=['on_enter_One_Shot_Type_Deciding']),
            State(name='One_Shot_Type_Waiting', on_enter=['on_enter_One_Shot_Type_Waiting']),
            State(name='Recurring_Type_Deciding', on_enter=['on_enter_Recurring_Type_Deciding']),
            State(name='Recurring_Type_Waiting', on_enter=['on_enter_Recurring_Type_Waiting']),
            State(name='Recurring_Detail_Deciding', on_enter=['on_enter_Recurring_Detail_Deciding']),
            State(name='Recurring_Detail_Waiting', on_enter=['on_enter_Recurring_Detail_Waiting']),
            State(name='One_Remind_Created', on_enter=['on_enter_One_Remind_Created']),
            State(name='Remind_Wait_For_Confirm', on_enter=['on_enter_Remind_Wait_For_Confirm']),
            State(name='Remind_Confirmed', on_enter=['on_enter_Remind_Confirmed']),
            State(name='Remind_Confirming', on_enter=['on_enter_Remind_Confirming']),
            State(name='Remind_Wait_For_User_Ack', on_enter=['on_enter_Remind_Wait_For_User_Ack']),
            State(name='Remind_Re_Notifying', on_enter=['on_enter_Remind_Re_Notifying']),
            State(name='Remind_Completed', on_enter=['on_enter_Remind_Completed']),
            State(name='Remind_No_User_Ack', on_enter=['on_enter_Remind_No_User_Ack']),
            State(name='One_Remind_Cancelled', on_enter=['on_enter_One_Remind_Cancelled']),
            State(name='Remind_No_Ack_Close', on_enter=['on_enter_Remind_No_Ack_Close']),
            State(name='User_Ack_Checking', on_enter=['on_enter_User_Ack_Checking'])
    ]

    __transitions = [
            {'trigger':'data_received', 'source':'Idle', 'dest':'Action_Type_Deciding'},
            {'trigger':'new_reminder', 'source':'Action_Type_Deciding', 'dest':'Type_Deciding'},
            {'trigger':'delete_reminder', 'source':'Action_Type_Deciding', 'dest':'Action_Reminder_Deleting'},
            {'trigger':'list_reminders', 'source':'Action_Type_Deciding', 'dest':'Action_Reminder_List'},
            {'trigger':'update_reminder', 'source':'Action_Type_Deciding', 'dest':'Action_Reminder_Updating'},
            {'trigger':'data_lost', 'source':'Action_Type_Deciding', 'dest':'Action_Type_Waiting'},
            {'trigger':'data_received', 'source':'Action_Type_Waiting', 'dest':'Action_Type_Deciding'},
            {'trigger':'data_completed', 'source':'Action_Reminder_Deleting', 'dest':'Idle'},
            {'trigger':'data_completed', 'source':'Action_Reminder_List', 'dest':'Idle'},
            {'trigger':'data_completed', 'source':'Action_Reminder_Updating', 'dest':'Idle'},
            {'trigger':'data_received', 'source':'Action_Reminder_List', 'dest':'User_Ack_Checking'},
            {'trigger':'data_lost', 'source':'Type_Deciding', 'dest':'Type_Waiting'},
            {'trigger':'data_received', 'source':'Type_Waiting', 'dest':'Type_Deciding'},
            {'trigger':'type_decided_one_shot', 'source':'Type_Deciding', 'dest':'One_Shot_Type_Deciding'},
            {'trigger':'data_lost', 'source':'One_Shot_Type_Deciding', 'dest':'One_Shot_Type_Waiting'},
            {'trigger':'data_received', 'source':'One_Shot_Type_Waiting', 'dest':'One_Shot_Type_Deciding'},
            {'trigger':'type_decided_recurring', 'source':'Type_Deciding', 'dest':'Recurring_Type_Deciding'},
            {'trigger':'data_lost', 'source':'Recurring_Type_Deciding', 'dest':'Recurring_Type_Waiting'},
            {'trigger':'data_received', 'source':'Recurring_Type_Waiting', 'dest':'Recurring_Type_Deciding'},
            {'trigger':'recurring_type_decided', 'source':'Recurring_Type_Deciding', 'dest':'Recurring_Detail_Deciding'},
            {'trigger':'data_lost', 'source':'Recurring_Detail_Deciding', 'dest':'Recurring_Detail_Waiting'},
            {'trigger':'data_received', 'source':'Recurring_Detail_Waiting', 'dest':'Recurring_Detail_Deciding'},
            {'trigger':'data_completed', 'source':'One_Shot_Type_Deciding', 'dest':'One_Remind_Created'},
            {'trigger':'data_completed', 'source':'Recurring_Detail_Deciding', 'dest':'One_Remind_Created'},
            {'trigger':'response_timeout', 'source':'One_Shot_Type_Deciding', 'dest':'One_Remind_Cancelled'},
            {'trigger':'response_timeout', 'source':'Recurring_Detail_Deciding', 'dest':'One_Remind_Cancelled'},
            {'trigger':'need_confirm', 'source':'One_Remind_Created', 'dest':'Remind_Wait_For_Confirm'},
            {'trigger':'data_received', 'source':'Remind_Wait_For_Confirm', 'dest':'Remind_Confirming'},
            {'trigger':'data_confirmed', 'source':'Remind_Confirming', 'dest':'Remind_Confirmed'},
            {'trigger':'data_confirmed', 'source':'One_Remind_Created', 'dest':'Remind_Confirmed'},
            {'trigger':'user_cancelled', 'source':'Remind_Confirming', 'dest':'One_Remind_Cancelled'},
            {'trigger':'need_confirm', 'source':'Remind_Confirming', 'dest':'Remind_Wait_For_Confirm'},
            {'trigger':'reminder_timeup', 'source':'Remind_Confirmed', 'dest':'Remind_Wait_For_User_Ack'},
            {'trigger':'reminder_timeup', 'source':'Idle', 'dest':'Remind_Wait_For_User_Ack'},
            {'trigger':'reminder_timeup', 'source':'Remind_No_User_Ack', 'dest':'Remind_Wait_For_User_Ack'},
            {'trigger':'reminder_timeup', 'source':'Remind_Wait_For_User_Ack', 'dest':'Remind_Re_Notifying'},
            {'trigger':'re_notification_sent', 'source':'Remind_Re_Notifying', 'dest':'Remind_Wait_For_User_Ack'},
            {'trigger':'reminder_timeout', 'source':'Remind_No_User_Ack', 'dest':'Remind_No_Ack_Close'},
            {'trigger':'data_received', 'source':'Remind_Wait_For_User_Ack', 'dest':'User_Ack_Checking'},
            {'trigger':'data_completed', 'source':'User_Ack_Checking', 'dest':'Idle'},
            {'trigger':'user_acknowledged', 'source':'User_Ack_Checking', 'dest':'Remind_Completed'},
            {'trigger':'user_not_acknowledged', 'source':'User_Ack_Checking', 'dest':'Remind_Wait_For_User_Ack'},
            {'trigger':'user_acknowledged_timeout', 'source':'Remind_Wait_For_User_Ack', 'dest':'Remind_No_User_Ack'},
            {'trigger':'back_to_idle', 'source':['Remind_Completed', 'Remind_Confirmed', 'Remind_No_Ack_Close', 'One_Remind_Cancelled', 'Remind_Wait_For_User_Ack'], 'dest':'Idle'},
            {'trigger':'force_idle', 'source':'*', 'dest':'Idle'},
    ]

    NAME:str = "ReminderAgent"
    SELF_INTRODUCTION = "This is a reminder agent that helps users set reminders for important events or tasks."

    SYS_DESC:str = SYS_DESC

    MAX_NOTIFICATION_TIMES = 1

    RESPONSE_TIMEOUT = 60  # seconds

    USER_ACK_TIMEOUT = 60

    RE_TRIGGER_REMINDER_TIMEOUT = 60*2

    def send_message(
        self,
        message: str | list,
        is_reminder_completed: bool = False,
        play_attention_chime: bool = False,
        conversation_state: str | None = None,
    ):
        super().send_message(
            message,
            is_reminder_completed,
            play_attention_chime,
            conversation_state,
        )
        if conversation_state == "closed":
            self.__cleanup_chat_history_keep_system()

    def init(self, model: Any = None):
        if model is not None:
            self.__chat_agent = ChatAgent(
            system_message=self.SYS_DESC,
            message_window_size=10,
            model=model,
            token_limit=8192, #change base on your input size
            )
        else:
            raise ValueError("Model must be provided for ReminderAgent initialization.")
        self.register(self.SELF_INTRODUCTION, self.NAME)
        self.__msgQueue = queue.Queue()
        self.__inference_task_list = queue.Queue()
        self.__active_json_obj = self.__load_reminder_from_file('active_reminders.json')
        self.__json_obj = self.__load_reminder_from_file('reminders.json')
        self.__active_event = threading.Event()
        self.__inference_executor = threading.Thread(target=self.__inference_loop, daemon=True)
        self.__inference_executor.start()
        self.__scheduler = BlockingScheduler()
        for reminder in self.__json_obj.get('items', []):
            try:
                self.__schedule_reminder(reminder)
            except (TypeError, ValueError) as e:
                AgentLogger.error(f"Failed to restore reminder {reminder.get('id', '')}: {e}")
        # self.__tid = threading.Thread(target=self.__scheduler.start, daemon=False)
        # self.__tid.start()
        self.__machine = Machine(model=self, states=self.__states, transitions=self.__transitions, initial='Idle')
        transition_logger = logging.getLogger('transitions')
        self.__active_loop = threading.Thread(target=self.__active_reminder_loop, daemon=True)
        self.__active_loop.start()
        self.__session_language_detected = None
        transition_logger.setLevel(logging.DEBUG)

    def __save_reminder_to_file(self, file_path: str='reminders.json'):
        try:
            with open(file_path, 'w') as file:
                json.dump(self.__json_obj, file, ensure_ascii=False, indent=4)
                AgentLogger.debug(f"Saved reminder data: {self.__json_obj}")
        except Exception as e:
            AgentLogger.error(f"Failed to save reminder data to {file_path}: {e}")

    def __save_active_reminder_to_file(self, file_path: str='active_reminders.json'):
        try:
            with open(file_path, 'w') as file:
                json.dump(self.__active_json_obj, file, ensure_ascii=False,indent=4)
                AgentLogger.debug(f"Saved active reminder data: {self.__active_json_obj}")
        except Exception as e:
            AgentLogger.error(f"Failed to save active reminder data to {file_path}: {e}")

    def __clear_active_reminders(self):
        self.__active_json_obj = {"items": []}
        self.__save_active_reminder_to_file()

    def __active_reminder_loop(self):
        """
        Visit the active reminder at the interval of 2 minutes, and send event if remain_times > 0.
        """
        wait_for_notify_items = 0
        while True:
            for reminder in self.__active_json_obj['items'][:]:
                remain_times = reminder['remain_times']
                if remain_times > 0:
                    reminder['remain_times'] = remain_times - 1
                    wait_for_notify_items += 1
                else:
                    self.__save_active_reminder_to_file()
            if wait_for_notify_items > 0:
                #clear all user message from chat history
                self.__cleanup_chat_history_keep_system()
                self.reminder_timeup()
            wait_for_notify_items = 0
            self.__active_event.clear()
            self.__active_event.wait(timeout=self.RE_TRIGGER_REMINDER_TIMEOUT)

    def __job_task(self, id: str, reminder_type: str):
        """ 
        The task to be executed when a reminder is triggered.
        When a one-shot reminder is triggered, it moves the reminder from reminders.json to active_reminders.json.
        When a recurring reminder is triggered, it just sends the reminder.
        """
        AgentLogger.info(f"Executing job task for reminder ID: {id}, type: {reminder_type}")
        for reminder in self.__json_obj['items'][:]:
            if reminder['id'] == id:
                json_obj = {}
                json_obj['id'] = id
                json_obj['reminder_content'] = reminder.get('reminder_content', '')
                json_obj['date_time'] = datetime.now().strftime("%Y.%m.%d %H:%M")
                json_obj['remain_times'] = self.MAX_NOTIFICATION_TIMES
                self.__active_json_obj['items'].append(json_obj)
                self.__save_active_reminder_to_file()
                if reminder.get('reminder_type') == 'one-shot':
                    self.__json_obj['items'].remove(reminder)
                    self.__save_reminder_to_file('reminders.json')
        self.__active_event.set()

    def __refine_scheduler(self):
        self.__schedule_reminder(self.__new_reminder)

    def __schedule_reminder(self, reminder: dict):
        reminder_type = reminder.get('reminder_type', '')
        id = reminder.get('id', '')
        if reminder_type == 'one-shot':
            date_time_str = reminder.get('date_time', '')
            datetime_obj = datetime.strptime(date_time_str, "%Y-%m-%d %H:%M")
            if datetime_obj:
                self.__scheduler.add_job(self.__job_task, 'date', run_date=datetime_obj, args=[id, reminder_type])
                AgentLogger.debug(f"One-shot reminder scheduled at {datetime_obj} with content: {id}")
        elif reminder_type == 'recurring':
            recurring_type = reminder.get('recurring_type', '')
            match recurring_type:
                case 'daily':
                    time_str = reminder.get('time', '')
                    hour, minute = utils.parse_time_string(time_str)
                    if hour is not None and minute is not None:
                        self.__scheduler.add_job(self.__job_task, 'cron', hour=hour, minute=minute, args=[id, reminder_type])
                        AgentLogger.debug(f"Daily recurring reminder scheduled at {hour}:{minute} with content: {id}")
                case 'weekly':
                    day_of_week = reminder.get('day_of_week', '')
                    formated_day_of_week = 'mon'
                    if day_of_week == 'Monday':
                        formated_day_of_week = 'mon'
                    elif day_of_week == 'Tuesday':
                        formated_day_of_week = 'tue'
                    elif day_of_week == 'Wednesday':
                        formated_day_of_week = 'wed'
                    elif day_of_week == 'Thursday':
                        formated_day_of_week = 'thu'
                    elif day_of_week == 'Friday':
                        formated_day_of_week = 'fri'
                    elif day_of_week == 'Saturday':
                        formated_day_of_week = 'sat'
                    elif day_of_week == 'Sunday':
                        formated_day_of_week = 'sun'
                    time_str = reminder.get('time', '')
                    hour, minute = utils.parse_time_string(time_str)
                    if hour is not None and minute is not None:
                        self.__scheduler.add_job(self.__job_task, 'cron', day_of_week=formated_day_of_week, hour=hour, minute=minute, args=[id, reminder_type])
                        AgentLogger.debug(f"Weekly recurring reminder scheduled on {formated_day_of_week} at {hour}:{minute} with content: {id}")
                case 'monthly':
                    day_of_month = reminder.get('day_of_month', '')
                    time_str = reminder.get('time', '')
                    hour, minute = utils.parse_time_string(time_str)
                    if hour is not None and minute is not None:
                        self.__scheduler.add_job(self.__job_task, 'cron', day=day_of_month, hour=hour, minute=minute, args=[id, reminder_type])
                        AgentLogger.debug(f"Monthly recurring reminder scheduled on day {day_of_month} at {hour}:{minute} with content: {id}")
                case 'yearly':
                    month = reminder.get('month', '')
                    day = reminder.get('day', '')
                    time_str = reminder.get('time', '')
                    hour, minute = utils.parse_time_string(time_str)
                    if hour is not None and minute is not None:
                        self.__scheduler.add_job(self.__job_task, 'cron', month=month, day=day, hour=hour, minute=minute, args=[id, reminder_type])
                        AgentLogger.debug(f"Yearly recurring reminder scheduled on {month}-{day} at {hour}:{minute} with content: {id}")
        AgentLogger.debug("Scheduler refined with current reminders.")
  
    def __load_reminder_from_file(self, file_path: str):
        try:
            with open(file_path, 'r') as file:
                return json.load(file)
        except Exception as e:
            AgentLogger.error(f"Failed to load reminder data from {file_path}: {e}")
            return {}

    def __inference_loop(self):
        while True:
            handler = self.__inference_task_list.get()
            try:
                handler()
            except Exception as e:
                AgentLogger.error(f"Error during inference execution: {e}")

    def _handle_recv_msg(self, data: str):
        print(f"Received message: {data}")
        if (data is None or data == ""):
            return
        valid_data = json.loads(data)
        if valid_data.get("control_command") == ControlMsgConst.RESET_AGENTS:
            self.__handle_reset_control()
            return
        self.__msgQueue.put(valid_data.get('user_message'))
        self.data_received()

    def __clear_queue(self, target_queue: queue.Queue):
        while not target_queue.empty():
            try:
                target_queue.get_nowait()
            except queue.Empty:
                break

    def __handle_reset_control(self):
        AgentLogger.debug("ReminderAgent received reset control command.")
        self.__clear_queue(self.__msgQueue)
        self.__clear_queue(self.__inference_task_list)
        self.__cleanup_chat_history()
        self.force_idle()

    def __exe_inference(self, handler):
        self.__inference_task_list.put((handler))
    
    def __data_lost_handler(self, response):
        question = utils.extract_json_from_response(response.msg.content)
        json_obj = json.loads(question)
        self.send_message(json_obj['response_to_user'], conversation_state="open")
        self.data_lost()

    def __response_timeout_handler(self):
        self.response_timeout()

    def __user_acknowledged_timeout_handler(self):
        self.user_acknowledged_timeout()

    def __get_reference_now(self) -> datetime:
        return datetime.now().replace(second=0, microsecond=0)

    def __extract_one_shot_reminder_rule_based(self, data: str) -> dict | None:
        if not data:
            return None

        reference_time = self.__get_reference_now()
        parsed_date_time = utils.try_parse_relative_datetime(data, reference_time)
        if not parsed_date_time:
            return None

        reminder_content = self.__extract_reminder_content(data)
        if not reminder_content:
            return None

        return {
            "date_time": parsed_date_time,
            "reminder_content": reminder_content,
            "response_to_user": "",
        }

    def __extract_reminder_content(self, data: str) -> str:
        if not data:
            return ""

        content = data.strip()
        reminder_clause_match = re.search(
            r"\b(?:(?:i\s+want\s+to|please)\s+)?(?:remind|reminder)\s+me\s+(?:to\s+)?(.+)",
            content,
            flags=re.IGNORECASE,
        )
        if reminder_clause_match:
            content = reminder_clause_match.group(1).strip()

        content = re.sub(
            r"\s*(?:in|after)\s+\d+\s+(?:minute|minutes|min|mins|hour|hours|day|days|week|weeks)\b.*$",
            "",
            content,
            flags=re.IGNORECASE,
        )
        content = re.sub(r"^[\s,.:;-]+|[\s,.:;-]+$", "", content)
        return content

    def __prompt_with_optional_message(self, base_template: str, data: str | None = None):
        prompt = base_template.format(message=data) if data else base_template
        prompt = self.__prepend_language_instruction(prompt)
        return self.__chat_agent.step(prompt)

    def __load_json_from_response(self, response, context: str) -> dict | None:
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for {context}: {json_content}")
        if not json_content:
            AgentLogger.error(f"Empty JSON content for {context}")
            return None
        try:
            return json.loads(json_content)
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error for {context}: {e}")
            return None

    def __handle_selection_prompt(
        self,
        *,
        data: str,
        template_with_message: str,
        template_without_message: str,
        context: str,
        key: str,
    ) -> tuple[dict | None, Any]:
        response = self.__prompt_with_optional_message(
            template_with_message if data else template_without_message,
            data,
        )
        result_obj = self.__load_json_from_response(response, context)
        if result_obj is None or key not in result_obj:
            self.__data_lost_handler(response)
            return None, response
        return result_obj, response

    def __step_json_prompt(
        self,
        prompt: str,
        context: str,
        *,
        data_lost_on_failure: bool = False,
        enforce_language_type: bool = True,
    ) -> tuple[dict | None, Any]:
        prompt = self.__prepend_language_instruction(prompt, enforce_language_type)
        response = self.__chat_agent.step(prompt)
        result_obj = self.__load_json_from_response(response, context)
        if result_obj is None and data_lost_on_failure:
            self.__data_lost_handler(response)
        return result_obj, response

    def __step_json_template(
        self,
        template: str,
        context: str,
        *,
        data_lost_on_failure: bool = False,
        enforce_language_type: bool = True,
        **format_kwargs,
    ) -> tuple[dict | None, Any]:
        return self.__step_json_prompt(
            template.format(**format_kwargs),
            context,
            data_lost_on_failure=data_lost_on_failure,
            enforce_language_type=enforce_language_type,
        )

    def __contains_any_marker(self, text: str, compact_text: str, markers: list[str]) -> bool:
        for marker in markers:
            marker_lower = marker.lower()
            marker_compact = marker_lower.replace(" ", "")
            if marker_lower in text or marker_compact in compact_text:
                return True
        return False

    def __detect_user_language_type_rule_based(self, data: str | None) -> str:
        if not data:
            return "unknown"

        text = data.strip().lower()

        if re.search(r"[\u4e00-\u9fff]", text):
            return "zh"
        if re.search(r"[\u3040-\u30ff]", text):
            return "ja"
        if re.search(r"[\uac00-\ud7af]", text):
            return "ko"
        if re.search(r"[\u0400-\u04ff]", text):
            return "ru"
        if re.search(r"[\u0600-\u06ff]", text):
            return "ar"

        english_markers = [
            "remind me", "set reminder", "delete", "update", "list", "show", "what", "which",
        ]
        spanish_markers = [
            "recordame", "recuérdame", "recordatorio", "eliminar", "actualizar", "listar",
        ]
        french_markers = [
            "rappelle", "rappel", "supprimer", "modifier", "liste", "affiche",
        ]
        german_markers = [
            "erinner", "erinnerung", "losch", "entfernen", "aktualis", "liste", "zeige",
        ]
        portuguese_markers = [
            "lembrete", "lembre", "apagar", "atualizar", "listar", "mostrar",
        ]
        italian_markers = [
            "promemoria", "ricorda", "elimina", "aggiorna", "mostra", "lista",
        ]
        turkish_markers = [
            "hatirlat", "hatırlat", "sil", "guncelle", "güncelle", "listele", "goster", "göster",
        ]

        marker_to_language = [
            (spanish_markers, "es"),
            (french_markers, "fr"),
            (german_markers, "de"),
            (portuguese_markers, "pt"),
            (italian_markers, "it"),
            (turkish_markers, "tr"),
            (english_markers, "en"),
        ]

        compact_text = re.sub(r"\s+", "", text)
        for markers, language_code in marker_to_language:
            if self.__contains_any_marker(text, compact_text, markers):
                return language_code

        if re.search(r"[a-z]", text):
            return "en"

        return "unknown"

    def __add_language_type_into_chat_history(self, language_type: str):
        language_map = {
            "zh": "Chinese",
            "en": "English",
            "es": "Spanish",
            "fr": "French",
            "de": "German",
            "pt": "Portuguese",
            "it": "Italian",
            "ja": "Japanese",
            "ko": "Korean",
            "ru": "Russian",
            "ar": "Arabic",
            "tr": "Turkish",
            "unknown": "Unknown",
        }
        language_name = language_map.get(language_type, "Unknown")
        context_message = f"[Session Context] User language type: {language_name} ({language_type})"
        base_msg = BaseMessage.make_assistant_message(
            role_name="language_detector",
            content=context_message,
        )
        self.__chat_agent.update_memory(message=base_msg, role=OpenAIBackendRole.ASSISTANT)
        AgentLogger.debug(f"Added language context into chat history: {context_message}")

    def __get_session_language_by_type(self, type:str) -> str:
        language_map = {
            "zh": "Chinese",
            "en": "English",
            "es": "Spanish",
            "fr": "French",
            "de": "German",
            "pt": "Portuguese",
            "it": "Italian",
            "ja": "Japanese",
            "ko": "Korean",
            "ru": "Russian",
            "ar": "Arabic",
            "tr": "Turkish",
            "unknown": "Unknown",
        }
        return language_map.get(type, "Unknown")

    def __prepend_language_instruction(self, prompt: str, enforce_language_type: bool = True) -> str:
        if not enforce_language_type:
            return prompt

        language_type = self.__session_language_detected if self.__session_language_detected else CM.get("system.default_language", "zh")
        language_name = self.__get_session_language_by_type(language_type)
        explicit_language_rule = (
            f"Please fill the field of response_to_user in {language_name}."
        )
        return f"{explicit_language_rule}\n{prompt}"

    def __ensure_session_language_context(self, data: str | None):
        if self.__session_language_detected is not None:
            return
        language_type = self.__detect_user_language_type_rule_based(data)
        self.__session_language_detected = language_type
        self.__add_language_type_into_chat_history(language_type)

    def __detect_action_type_rule_based(self, data: str | None) -> int | None:
        if not data:
            return None

        text = data.strip().lower()
        compact_text = re.sub(r"\s+", "", text)

        reminder_markers = [
            "提醒", "闹钟", "备忘", "reminder", "recordatorio", "rappel", "erinnerung",
            "promemoria", "lembrete", "напомин", "تذكير", "hatirlat",
        ]
        list_markers = [
            "我有哪些", "有哪些", "有什么", "查看", "列出", "列表", "清单", "所有", "全部",
            "list", "show", "display", "what", "which", "all",
            "lista", "listar", "mostrar", "quais", "cuáles", "cuales",
            "liste", "montre", "affiche", "welche", "zeige", "spis", "спис", "какие",
            "قائمة", "اعرض", "ما", "hangi", "listele", "goster",
        ]
        question_markers = ["?", "吗", "么", "哪些", "什么", "多少", "which", "what", "quais", "cuál", "quelle", "welche", "какие", "ما"]
        delete_markers = [
            "删除", "删掉", "取消", "去掉", "移除", "delete", "remove", "cancel",
            "borrar", "eliminar", "supprimer", "losch", "entfernen", "cancell", "rimuov",
            "удал", "отмен", "حذف", "إلغاء", "sil", "kaldir",
        ]
        update_markers = [
            "修改", "更新", "更改", "改成", "改到", "change", "update", "modify", "edit",
            "actualizar", "modificar", "cambiar", "mettreajour", "modifier", "andern", "aktualis",
            "aggiorna", "alterar", "измен", "обнов", "تحديث", "عدل", "guncelle", "degistir",
        ]
        create_markers = [
            "提醒我", "新增", "新建", "创建", "设置提醒", "设个提醒",
            "remind me", "set reminder", "create reminder", "new reminder", "add reminder",
            "recordame", "recuérdame", "crear recordatorio", "agregar recordatorio",
            "rappelle-moi", "ajouter rappel", "creer rappel", "erinnere mich", "erstelle erinnerung",
            "aggiungi promemoria", "crea promemoria", "lembre-me", "criar lembrete",
            "напомни", "создай напомин", "ذكرني", "أنشئ تذكير", "beni hatirlat",
        ]

        has_reminder = self.__contains_any_marker(text, compact_text, reminder_markers)
        scores = {1: 0, 2: 0, 4: 0, 5: 0}

        if has_reminder:
            scores[1] += 1
            scores[4] += 1
            scores[5] += 1

        if self.__contains_any_marker(text, compact_text, list_markers):
            scores[1] += 2
        if self.__contains_any_marker(text, compact_text, question_markers) and has_reminder:
            scores[1] += 1

        if self.__contains_any_marker(text, compact_text, create_markers):
            scores[2] += 3
        if self.__contains_any_marker(text, compact_text, delete_markers):
            scores[4] += 3
        if self.__contains_any_marker(text, compact_text, update_markers):
            scores[5] += 3

        best_action = 1
        best_score = -1
        for action, score in scores.items():
            if score > best_score:
                best_action = action
                best_score = score
        top_count = sum(1 for score in scores.values() if score == best_score and score > 0)

        # Only take deterministic path on high-confidence and non-tie result.
        if best_score >= 3 and top_count == 1:
            return best_action

        return None

    def __handle_Action_Type_Deciding(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        AgentLogger.debug(f"Data received for action type deciding: {data}")
        # self.__ensure_session_language_context(data)
        self.__session_language_detected = self.__detect_user_language_type_rule_based(data)
        action_type = self.__detect_action_type_rule_based(data)
        result_obj = None

        if action_type is None:
            result_obj, _ = self.__handle_selection_prompt(
                data=data,
                template_with_message=ACTION_TYPE_TEMPLATES["with_message"],
                template_without_message=ACTION_TYPE_TEMPLATES["without_message"],
                context="action type deciding",
                key="action_type",
            )
            if result_obj is None:
                return
            action_type = int(result_obj["action_type"])
        else:
            AgentLogger.debug(f"Rule-based action type matched: {action_type}")
            self.__add_user_msg_into_chat_history(data)

        if action_type == 0:
            AgentLogger.debug("Action type can't be decided.")
            response_to_user = result_obj.get("response_to_user", "") if result_obj else ""
            self.send_message(response_to_user, conversation_state="closed")
            self.data_lost()
        elif action_type == 1:
            AgentLogger.debug("Action type is to list all reminders.")
            self.list_reminders()
        elif action_type == 2:
            AgentLogger.debug("Action type is to create a new reminder.")
            self.__new_reminder = {}
            self.new_reminder()
        elif action_type == 3:
            AgentLogger.debug("Action type is to create a reminder but the information is not clear.")
            response_to_user = result_obj.get("response_to_user", "") if result_obj else ""
            self.send_message(response_to_user, conversation_state="open")
            self.data_lost()
        elif action_type == 4:
            AgentLogger.debug("Action type is to delete a reminder.")
            self.delete_reminder()
        elif action_type == 5:
            AgentLogger.debug("Action type is to update a reminder.")
            self.update_reminder()
        else:
            AgentLogger.debug("Action type is not clear.")

    def __handle_Action_List_Reminders(self):
        str_reminders = json.dumps(self.__json_obj, ensure_ascii=False)
        str_active_reminders = json.dumps(self.__active_json_obj, ensure_ascii=False)
        result_obj, _ = self.__step_json_template(
            LIST_REMINDERS_TEMPLATE,
            "action list all reminders",
            datetime=utils.get_current_timestamp(),
            active_reminders=str_active_reminders,
            ongoing_reminders=str_reminders,
        )
        if result_obj is None:
            return
        if result_obj["need_confirmation"] == 1:
            self.send_message(result_obj["response_to_user"], conversation_state="open")
        else:
            self.send_message(result_obj["response_to_user"], conversation_state="closed")
            self.data_completed()
    
    def __handle_Action_Delete_Reminder(self):
        str_reminders = json.dumps(self.__json_obj, ensure_ascii=False)
        result_obj, _ = self.__step_json_template(
            DELETE_REMINDER_TEMPLATE,
            "action delete reminder",
            date_time=utils.get_current_timestamp(),
            reminders=str_reminders,
        )
        if result_obj is None:
            return
        if "items" not in result_obj:
            AgentLogger.debug("No items found for deletion.")
        else:
            reminder_ids = result_obj["items"]
            for reminder in self.__json_obj['items'][:]:
                if reminder['id'] in reminder_ids:
                    self.__json_obj['items'].remove(reminder)
                    AgentLogger.debug(f"Deleted reminder with ID: {reminder['id']}")
            self.__save_reminder_to_file('reminders.json')
        self.send_message(result_obj["response_to_user"], True, conversation_state="closed")
        self.data_completed()

    def __handle_Action_Update_Reminder(self):
        result_obj, _ = self.__step_json_prompt(
            UPDATE_REMINDER_TEMPLATE,
            "action update reminder",
        )
        if result_obj is None:
            return
        self.send_message(result_obj.get("response_to_user", ""), conversation_state="closed")
        self.data_completed()

    def __handle_Type_Deciding(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        AgentLogger.debug(f"Data received for type deciding: {data}")
        result_obj, response = self.__handle_selection_prompt(
            data=data,
            template_with_message=REMINDER_TYPE_TEMPLATES["with_message"],
            template_without_message=REMINDER_TYPE_TEMPLATES["without_message"],
            context="type deciding",
            key="reminder_type",
        )
        if result_obj is None:
            return

        match result_obj["reminder_type"]:
            case "one-shot":
                AgentLogger.debug("Determined as one-shot reminder.")
                self.__new_reminder['reminder_type'] = 'one-shot'
                self.type_decided_one_shot()
            case "recurring":
                AgentLogger.debug("Determined as recurring reminder.")
                self.__new_reminder['reminder_type'] = 'recurring'
                self.type_decided_recurring()
            case _:
                AgentLogger.debug("Could not determine reminder type, waiting for more data.")
                self.__data_lost_handler(response)

    def __handle_Recurring_Type_Deciding(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        AgentLogger.debug(f"Data received for recurring type deciding: {data}")
        result_obj, response = self.__handle_selection_prompt(
            data=data,
            template_with_message=RECURRING_TYPE_TEMPLATES["with_message"],
            template_without_message=RECURRING_TYPE_TEMPLATES["without_message"],
            context="recurring type deciding",
            key="recurring_type",
        )
        if result_obj is None:
            return

        match result_obj["recurring_type"]:
            case "daily" | "weekly" | "monthly" | "yearly":
                AgentLogger.debug(f"Determined as {result_obj['recurring_type']} recurring reminder.")
                self.__new_reminder['recurring_type'] = result_obj["recurring_type"]
                self.recurring_type_decided()
            case _:
                AgentLogger.debug("Could not determine recurring reminder type, waiting for more data.")
                self.__data_lost_handler(response)

    def __handle_Recurring_Detail_Deciding(self):
        recurring_type = self.__new_reminder.get('recurring_type')
        AgentLogger.debug(f"Handling recurring detail deciding for type: {recurring_type}")
        spec = RECURRING_DETAIL_SPECS.get(recurring_type)
        if spec is None:
            AgentLogger.error(f"Unsupported recurring reminder type: {recurring_type}")
            self.send_message("I couldn't determine the recurring schedule type. Please try again.", conversation_state="open")
            self.data_lost()
            return

        self.__handle_recurring_detail_extraction(spec)

    def __handle_recurring_detail_extraction(self, spec: dict):
        data = utils.combine_data_from_queue(self.__msgQueue)
        AgentLogger.debug(
            f"Data received for recurring {spec['label']} detail deciding: {data}"
        )

        prompt = RECURRING_DETAIL_TEMPLATE.format(
            label=spec['label'],
            input_prefix=f'Based on the input "{data}" and ' if data else '',
            required_points=spec['required_points'],
            output_schema=spec['output_schema'],
            examples=spec['examples'],
        )
        result_obj, response = self.__step_json_prompt(
            prompt,
            f"recurring {spec['label']} detail deciding",
        )
        if result_obj is None:
            self.__data_lost_handler(response)
            return
        if "response_to_user" in result_obj:
            AgentLogger.debug(f"Response to user: {result_obj['response_to_user']}")
            self.send_message(result_obj['response_to_user'], conversation_state="open")
            self.data_lost()
            return
        try:
            self.__new_reminder['id'] = utils.generate_unique_id()
            for field in spec['fields']:
                self.__new_reminder[field] = result_obj[field]
            self.data_completed()
        except KeyError as e:
            AgentLogger.error(f"Recurring detail extraction error: {e}")
            self.__data_lost_handler(response)

    def __handle_One_Shot_Type_Deciding(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        AgentLogger.debug(f"Data received for one-shot type deciding: {data}")
        reference_time = self.__get_reference_now()
        parsed_relative_date_time = utils.try_parse_relative_datetime(data, reference_time) if data else None
        rule_based_result = self.__extract_one_shot_reminder_rule_based(data)
        if rule_based_result is not None:
            AgentLogger.debug(f"Rule-based one-shot extraction succeeded: {rule_based_result}")
            self.__new_reminder['id'] = utils.generate_unique_id()
            self.__new_reminder['date_time'] = rule_based_result['date_time']
            self.__new_reminder['reminder_content'] = rule_based_result['reminder_content']
            self.data_completed()
            return

        if data:
            result_obj, _ = self.__step_json_template(
                ONE_SHOT_TEMPLATES["with_message"],
                "one-shot type deciding",
                current_time=utils.get_current_timestamp(),
                message=data,
            )
        else:
            result_obj, _ = self.__step_json_template(
                ONE_SHOT_TEMPLATES["without_message"],
                "one-shot type deciding",
                current_time=utils.get_current_timestamp(),
            )
        if result_obj is None:
            self.data_lost()
            return
        if 'date_time' not in result_obj:
            self.data_lost()
            self.send_message(result_obj.get("response_to_user", ""), conversation_state="open")
            return
        date_time_match = result_obj['date_time']
        reminder_content = result_obj['reminder_content']
        if parsed_relative_date_time and date_time_match != parsed_relative_date_time:
            AgentLogger.debug(
                f"Overriding model relative datetime {date_time_match} with parsed value {parsed_relative_date_time}."
            )
            date_time_match = parsed_relative_date_time
        AgentLogger.debug(f"Extracted date and time: {date_time_match}, reminder content: {reminder_content}")
        if not utils.is_valid_date_time_format(date_time_match):
            AgentLogger.debug("Extracted date and time format is invalid, asking for more information.")
            self.data_lost()
            self.send_message(result_obj.get("response_to_user", ""), conversation_state="open")
        else:
            AgentLogger.debug("Extracted date and time format is valid.")
            self.__new_reminder['id'] = utils.generate_unique_id()
            self.__new_reminder['date_time'] = date_time_match
            self.__new_reminder['reminder_content'] = reminder_content
            self.data_completed()

    def __handle_reminder_created(self):
        AgentLogger.debug(f"Reminder created with data: {self.__new_reminder}")
        result_obj, _ = self.__step_json_template(
            DUPLICATE_REMINDER_TEMPLATE,
            "duplicate checking",
            reminder_content=json.dumps(self.__json_obj, ensure_ascii=False),
            new_reminder=json.dumps(self.__new_reminder, ensure_ascii=False),
        )
        if result_obj is None:
            return
        if result_obj["status"] == "duplicated":
            AgentLogger.debug("Reminder is a duplicate, notifying user.")
            self.need_confirm()
            self.send_message(result_obj["response_to_user"], conversation_state="open")
        else:
            #result_obj, _ = self.__step_json_template(
            #REMINDER_CONFIRM_TEMPLATES["with_message"],
            #"reminder confirming",
            #user_response=json.dumps(self.__new_reminder, ensure_ascii=False),
            #)
            self.data_confirmed()
            self.send_message(result_obj["response_to_user"], True, conversation_state="closed")
        if result_obj is None:
            return

    def __handle_reminder_confirming(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        if data:
            result_obj, _ = self.__step_json_template(
                REMINDER_CONFIRM_TEMPLATES["with_message"],
                "reminder confirming",
                user_response=data,
            )
        else:
            result_obj, _ = self.__step_json_prompt(
                REMINDER_CONFIRM_TEMPLATES["without_message"],
                "reminder confirming",
            )
        if result_obj is None:
            return
        if result_obj["status"] == "valid":
            self.data_confirmed()
            self.send_message(result_obj["response_to_user"], True, conversation_state="closed")
        elif result_obj["status"] == "need_clarification":
            self.need_confirm()
            self.send_message(result_obj["response_to_user"], False, conversation_state="open")
        else:
            self.user_cancelled()
            self.send_message(result_obj["response_to_user"], False, conversation_state="closed")

    def __handle_reminder_confirmed(self):
        AgentLogger.debug("User confirmed the reminder.")
        self.__json_obj['items'].append(self.__new_reminder)
        self.__save_reminder_to_file()
        self.__refine_scheduler()
        self.__cleanup_chat_history()
        self.back_to_idle()

    def __handle_reminder_wait_for_user_ack(self):
        AgentLogger.debug("Waiting for user acknowledgment of the reminder.")
        result_obj, _ = self.__step_json_template(
            ACTIVE_REMINDER_ABSTRACT_TEMPLATE,
            "active reminder messages",
            enforce_language_type=False,
            active_reminders=json.dumps(self.__active_json_obj, ensure_ascii=False),
        )
        if result_obj is None:
            return
        for message in result_obj.get("reminder_message", []):
            self.send_message(message, False, play_attention_chime=True, conversation_state="closed")

        self.__clear_active_reminders()
        self.back_to_idle()

    def __handle_remind_re_notifying(self):
        AgentLogger.debug("Re-notifying the active reminder.")
        # self.__handle_reminder_wait_for_user_ack()
        self.re_notification_sent()
    
    def __handle_reminder_completed(self):
        AgentLogger.debug("User acknowledged the reminder successfully.")
        result_obj, _ = self.__step_json_template(
            ACTIVE_REMINDER_CLOSED_TEMPLATE,
            "closed reminder messages",
            active_reminders=json.dumps(self.__active_json_obj, ensure_ascii=False),
        )
        if result_obj is not None:
            self.send_message(result_obj["response_to_user"], True, conversation_state="closed")

        self.__clear_active_reminders()
        self.__cleanup_chat_history()
        self.back_to_idle()

    def __handle_One_Remind_Cancelled(self):
        AgentLogger.debug("Handling One_Remind_Cancelled state.")
        self.__cleanup_chat_history()
        self.back_to_idle()

    def __handle_Remind_No_Ack_Close(self):
        AgentLogger.debug("Handling Remind_No_Ack_Close state.")
        self.__cleanup_chat_history()
        self.back_to_idle()

    def __handle_User_Ack_Checking(self):
        AgentLogger.debug("Handling User_Ack_Checking state.")
        data = utils.combine_data_from_queue(self.__msgQueue)
        result_obj, _ = self.__step_json_template(
            USER_ACK_CHECKING_TEMPLATE,
            "user acknowledgment",
            message=data,
        )
        if result_obj is None:
            return
        if result_obj["user_acknowledged"] == 1 or result_obj["user_acknowledged"] == True:
            self.__clear_active_reminders()
            self.user_acknowledged()
        else:
            self.force_idle()

    def __cleanup_chat_history(self):
        self.__cleanup_chat_history_keep_system()
        AgentLogger.debug("Chat history cleared.")

    def __cleanup_chat_history_keep_system(self):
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
    
    def __add_user_msg_into_chat_history(self, message: str):
        base_msg = BaseMessage.make_user_message(role_name="user", content=message)
        self.__chat_agent.update_memory(message=base_msg, role=OpenAIBackendRole.USER)
        AgentLogger.debug(f"Added user message into chat history: {message}")

    def on_enter_Type_Deciding(self):
        AgentLogger.debug("Entering Type_Deciding state.")
        # Further implementation for Type_Deciding can be added here
        self.__exe_inference(self.__handle_Type_Deciding)

    def on_enter_Type_Waiting(self):
        AgentLogger.debug("Entering Type_Waiting state.")

    def on_enter_Recurring_Type_Deciding(self):
        AgentLogger.debug("Entering Recurring_Type_Deciding state.")
        self.__exe_inference(self.__handle_Recurring_Type_Deciding)

    def on_enter_Recurring_Type_Waiting(self):
        AgentLogger.debug("Entering Recurring_Type_Waiting state.")

    def on_enter_Recurring_Detail_Deciding(self):
        AgentLogger.debug("Entering Recurring_Detail_Deciding state.")
        self.__exe_inference(self.__handle_Recurring_Detail_Deciding)

    def on_enter_Recurring_Detail_Waiting(self):
        AgentLogger.debug("Entering Recurring_Detail_Waiting state.")

    def on_enter_One_Shot_Type_Deciding(self):
        AgentLogger.debug("Entering One_Shot_Type_Deciding state.")
        self.__exe_inference(self.__handle_One_Shot_Type_Deciding)

    def on_enter_One_Shot_Type_Waiting(self):
        AgentLogger.debug("Entering One_Shot_Type_Waiting state.")

    def on_enter_One_Remind_Created(self):
        AgentLogger.debug("Entering One_Remind_Created state.")
        self.__exe_inference(self.__handle_reminder_created)
    
    def on_enter_Remind_Confirmed(self):
        AgentLogger.debug("Entering Remind_Confirmed state.")
        self.__exe_inference(self.__handle_reminder_confirmed)
    
    def on_enter_Remind_Wait_For_User_Ack(self):
        AgentLogger.debug("Entering Remind_Wait_For_User_Ack state.")
        self.__exe_inference(self.__handle_reminder_wait_for_user_ack)
        # self.__response_timer = threading.Timer(self.USER_ACK_TIMEOUT, self.__user_acknowledged_timeout_handler).start()

    def on_enter_Remind_Re_Notifying(self):
        AgentLogger.debug("Entering Remind_Re_Notifying state.")
        self.__exe_inference(self.__handle_remind_re_notifying)

    def on_enter_Remind_Completed(self):
        AgentLogger.debug("Entering Remind_Completed state.")
        self.__exe_inference(self.__handle_reminder_completed)

    def on_enter_Action_Type_Deciding(self):
        AgentLogger.debug("Entering Action_Type_Deciding state.")
        self.__exe_inference(self.__handle_Action_Type_Deciding)

    def on_enter_Action_Type_Waiting(self):
        AgentLogger.debug("Entering Action_Type_Waiting state.")

    def on_enter_Remind_Confirming(self):
        AgentLogger.debug("Entering Remind_Confirming state.")
        self.__exe_inference(self.__handle_reminder_confirming)

    def on_enter_Remind_Wait_For_Confirm(self):
        AgentLogger.debug("Entering Remind_Wait_For_Confirm state.")

    def on_enter_One_Remind_Cancelled(self):
        AgentLogger.debug("Entering One_Remind_Cancelled state.")
        self.__exe_inference(self.__handle_One_Remind_Cancelled)

    def on_enter_Idle(self):
        AgentLogger.debug("Entering Idle state.")
        self.__new_reminder = {}
        self.__session_language_detected = None

    def on_enter_Action_Reminder_List(self):
        AgentLogger.debug("Entering Action_Reminder_List state.")
        self.__exe_inference(self.__handle_Action_List_Reminders)

    def on_enter_Action_Reminder_Deleting(self):
        AgentLogger.debug("Entering Action_Reminder_Deleting state.")
        self.__exe_inference(self.__handle_Action_Delete_Reminder)

    def on_enter_Remind_No_Ack_Close(self):
        AgentLogger.debug("Entering Remind_No_Ack_Close state.")
        self.__exe_inference(self.__handle_Remind_No_Ack_Close)

    def on_enter_Remind_No_User_Ack(self):
        AgentLogger.debug("Entering Remind_No_User_Ack state.")

    def on_enter_User_Ack_Checking(self):
        AgentLogger.debug("Entering User_Ack_Checking state.")
        self.__exe_inference(self.__handle_User_Ack_Checking)

    def start(self):
        self.__scheduler.start()
    
agent_model = ReminderAgent()
agent_model.start()
