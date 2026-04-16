from sympy import re, true
from base_proxy import BaseProxy
from typing import Any
from camel.agents import ChatAgent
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

class ReminderAgent(BaseProxy):
    __states = [
            State(name='Idle', on_enter=['on_enter_Idle']),
            State(name='Action_Type_Deciding', on_enter=['on_enter_Action_Type_Deciding']),
            State(name='Action_Type_Not_Decided', on_enter=['on_enter_Action_Type_Not_Decided']),
            State(name='Action_Reminder_Deleting', on_enter=['on_enter_Action_Reminder_Deleting']),
            State(name='Action_Reminder_List', on_enter=['on_enter_Action_Reminder_List']),
            State(name='Action_Reminder_Updating', on_enter=['on_enter_Action_Reminder_Updating']),
            State(name='Basic_Req_Deciding', on_enter=['on_enter_Basic_Req_Deciding']),
            State(name='Basic_Req_Not_Decided', on_enter=['on_enter_Basic_Req_Not_Decided']),
            State(name='Type_Deciding', on_enter=['on_enter_Type_Deciding']),
            State(name='Type_Not_Decided', on_enter=['on_enter_Type_Not_Decided']),
            State(name='One_Shot_Type_Deciding', on_enter=['on_enter_One_Shot_Type_Deciding']),
            State(name='One_Shot_Type_Not_Decided', on_enter=['on_enter_One_Shot_Type_Not_Decided']),
            State(name='Recurring_Type_Deciding', on_enter=['on_enter_Recurring_Type_Deciding']),
            State(name='Recurring_Type_Not_Decided', on_enter=['on_enter_Recurring_Type_Not_Decided']),
            State(name='Recurring_Type_Daily_Deciding', on_enter=['on_enter_Recurring_Type_Daily_Deciding']),
            State(name='Recurring_Type_Weekly_Deciding', on_enter=['on_enter_Recurring_Type_Weekly_Deciding']),
            State(name='Recurring_Type_Monthly_Deciding', on_enter=['on_enter_Recurring_Type_Monthly_Deciding']),
            State(name='Recurring_Type_Yearly_Deciding', on_enter=['on_enter_Recurring_Type_Yearly_Deciding']),
            State(name='Recurring_Type_Weekly_Not_Decided', on_enter=['on_enter_Recurring_Type_Weekly_Not_Decided']),
            State(name='Recurring_Type_Monthly_Not_Decided', on_enter=['on_enter_Recurring_Type_Monthly_Not_Decided']),
            State(name='Recurring_Type_Yearly_Not_Decided', on_enter=['on_enter_Recurring_Type_Yearly_Not_Decided']),
            State(name='Recurring_Type_Daily_Not_Decided', on_enter=['on_enter_Recurring_Type_Daily_Not_Decided']),
            State(name='One_Remind_Created', on_enter=['on_enter_One_Remind_Created']),
            State(name='Remind_Wait_For_Confirm', on_enter=['on_enter_Remind_Wait_For_Confirm']),
            State(name='Remind_Confirmed', on_enter=['on_enter_Remind_Confirmed']),
            State(name='Remind_Confirming', on_enter=['on_enter_Remind_Confirming']),
            State(name='Remind_Wait_For_User_Ack', on_enter=['on_enter_Remind_Wait_For_User_Ack']),
            State(name='Remind_Completed', on_enter=['on_enter_Remind_Completed']),
            State(name='Remind_No_User_Ack', on_enter=['on_enter_Remind_No_User_Ack']),
            State(name='One_Remind_Cancelled', on_enter=['on_enter_One_Remind_Cancelled']),
            State(name='Remind_No_Ack_Close', on_enter=['on_enter_Remind_No_Ack_Close']),
            State(name='User_Ack_Checking', on_enter=['on_enter_User_Ack_Checking'])
    ]

    __transitions = [
            {'trigger':'data_received', 'source':'Idle', 'dest':'Action_Type_Deciding'},
            {'trigger':'data_lost', 'source':'Action_Type_Deciding', 'dest':'Action_Type_Not_Decided'},
            {'trigger':'data_received', 'source':'Action_Type_Not_Decided', 'dest':'Action_Type_Deciding'},
            {'trigger':'new_reminder', 'source':'Action_Type_Deciding', 'dest':'Type_Deciding'},
            {'trigger':'delete_reminder', 'source':'Action_Type_Deciding', 'dest':'Action_Reminder_Deleting'},
            {'trigger':'list_reminders', 'source':'Action_Type_Deciding', 'dest':'Action_Reminder_List'},
            {'trigger':'update_reminder', 'source':'Action_Type_Deciding', 'dest':'Action_Reminder_Updating'},
            {'trigger':'data_lost', 'source':'Action_Type_Deciding', 'dest':'Idle'},
            {'trigger':'data_completed', 'source':'Action_Reminder_Deleting', 'dest':'Idle'},
            {'trigger':'data_completed', 'source':'Action_Reminder_List', 'dest':'Idle'},
            {'trigger':'data_completed', 'source':'Action_Reminder_Updating', 'dest':'Idle'},
            {'trigger':'data_received', 'source':'Action_Reminder_List', 'dest':'User_Ack_Checking'},
            {'trigger':'data_lost', 'source':'Basic_Req_Deciding', 'dest':'Basic_Req_Not_Decided'},
            {'trigger':'data_received', 'source':'Basic_Req_Not_Decided', 'dest':'Basic_Req_Deciding'},
            {'trigger':'data_completed', 'source':'Basic_Req_Deciding', 'dest':'Type_Deciding'},
            {'trigger':'data_lost', 'source':'Type_Deciding', 'dest':'Type_Not_Decided'},
            {'trigger':'data_received', 'source':'Type_Not_Decided', 'dest':'Type_Deciding'},
            {'trigger':'type_decided_one_shot', 'source':'Type_Deciding', 'dest':'One_Shot_Type_Deciding'},
            {'trigger':'data_lost', 'source':'One_Shot_Type_Deciding', 'dest':'One_Shot_Type_Not_Decided'},
            {'trigger':'data_received', 'source':'One_Shot_Type_Not_Decided', 'dest':'One_Shot_Type_Deciding'},
            {'trigger':'type_decided_recurring', 'source':'Type_Deciding', 'dest':'Recurring_Type_Deciding'},
            {'trigger':'data_lost', 'source':'Recurring_Type_Deciding', 'dest':'Recurring_Type_Not_Decided'},
            {'trigger':'data_received', 'source':'Recurring_Type_Not_Decided', 'dest':'Recurring_Type_Deciding'},
            {'trigger':'recurring_type_decided_daily', 'source':'Recurring_Type_Deciding', 'dest':'Recurring_Type_Daily_Deciding'},
            {'trigger':'recurring_type_decided_weekly', 'source':'Recurring_Type_Deciding', 'dest':'Recurring_Type_Weekly_Deciding'},
            {'trigger':'recurring_type_decided_monthly', 'source':'Recurring_Type_Deciding', 'dest':'Recurring_Type_Monthly_Deciding'},
            {'trigger':'recurring_type_decided_yearly', 'source':'Recurring_Type_Deciding', 'dest':'Recurring_Type_Yearly_Deciding'},
            {'trigger':'data_lost', 'source':'Recurring_Type_Daily_Deciding', 'dest':'Recurring_Type_Daily_Not_Decided'},
            {'trigger':'data_received', 'source':'Recurring_Type_Daily_Not_Decided', 'dest':'Recurring_Type_Daily_Deciding'},
            {'trigger':'data_lost', 'source':'Recurring_Type_Weekly_Deciding', 'dest':'Recurring_Type_Weekly_Not_Decided'},
            {'trigger':'data_received', 'source':'Recurring_Type_Weekly_Not_Decided', 'dest':'Recurring_Type_Weekly_Deciding'},
            {'trigger':'data_lost', 'source':'Recurring_Type_Monthly_Deciding', 'dest':'Recurring_Type_Monthly_Not_Decided'},
            {'trigger':'data_received', 'source':'Recurring_Type_Monthly_Not_Decided', 'dest':'Recurring_Type_Monthly_Deciding'},
            {'trigger':'data_lost', 'source':'Recurring_Type_Yearly_Deciding', 'dest':'Recurring_Type_Yearly_Not_Decided'},
            {'trigger':'data_received', 'source':'Recurring_Type_Yearly_Not_Decided', 'dest':'Recurring_Type_Yearly_Deciding'},
            {'trigger':'data_completed', 'source':'One_Shot_Type_Deciding', 'dest':'One_Remind_Created'},
            {'trigger':'data_completed', 'source':'Recurring_Type_Daily_Deciding', 'dest':'One_Remind_Created'},
            {'trigger':'data_completed', 'source':'Recurring_Type_Weekly_Deciding', 'dest':'One_Remind_Created'},
            {'trigger':'data_completed', 'source':'Recurring_Type_Monthly_Deciding', 'dest':'One_Remind_Created'},
            {'trigger':'data_completed', 'source':'Recurring_Type_Yearly_Deciding', 'dest':'One_Remind_Created'},
            {'trigger':'response_timeout', 'source':'One_Shot_Type_Not_Decided', 'dest':'One_Remind_Cancelled'},
            {'trigger':'response_timeout', 'source':'Recurring_Type_Daily_Not_Decided', 'dest':'One_Remind_Cancelled'},
            {'trigger':'response_timeout', 'source':'Recurring_Type_Weekly_Not_Decided', 'dest':'One_Remind_Cancelled'},
            {'trigger':'response_timeout', 'source':'Recurring_Type_Monthly_Not_Decided', 'dest':'One_Remind_Cancelled'},
            {'trigger':'response_timeout', 'source':'Recurring_Type_Yearly_Not_Decided', 'dest':'One_Remind_Cancelled'},
            {'trigger':'need_confirm', 'source':'One_Remind_Created', 'dest':'Remind_Wait_For_Confirm'},
            {'trigger':'data_received', 'source':'Remind_Wait_For_Confirm', 'dest':'Remind_Confirming'},
            {'trigger':'data_confirmed', 'source':'Remind_Confirming', 'dest':'Remind_Confirmed'},
            {'trigger':'data_confirmed', 'source':'One_Remind_Created', 'dest':'Remind_Confirmed'},
            {'trigger':'user_cancelled', 'source':'Remind_Confirming', 'dest':'One_Remind_Cancelled'},
            {'trigger':'need_confirm', 'source':'Remind_Confirming', 'dest':'Remind_Wait_For_Confirm'},
            {'trigger':'reminder_timeup', 'source':'Remind_Confirmed', 'dest':'Remind_Wait_For_User_Ack'},
            {'trigger':'reminder_timeup', 'source':'Idle', 'dest':'Remind_Wait_For_User_Ack'},
            {'trigger':'reminder_timeup', 'source':'Remind_No_User_Ack', 'dest':'Remind_Wait_For_User_Ack'},
            {'trigger':'reminder_timeup', 'source':'Remind_Wait_For_User_Ack', 'dest':'Remind_Wait_For_User_Ack'},
            {'trigger':'reminder_timeout', 'source':'Remind_No_User_Ack', 'dest':'Remind_No_Ack_Close'},
            {'trigger':'data_received', 'source':'Remind_Wait_For_User_Ack', 'dest':'User_Ack_Checking'},
            {'trigger':'user_acknowledged', 'source':'User_Ack_Checking', 'dest':'Remind_Completed'},
            {'trigger':'user_not_acknowledged', 'source':'User_Ack_Checking', 'dest':'Remind_Wait_For_User_Ack'},
            {'trigger':'user_acknowledged_timeout', 'source':'Remind_Wait_For_User_Ack', 'dest':'Remind_No_User_Ack'},
            {'trigger':'back_to_idle', 'source':['Remind_Completed', 'Remind_Confirmed', 'Remind_No_Ack_Close', 'One_Remind_Cancelled'], 'dest':'Idle'},
    ]

    NAME:str = "ReminderAgent"
    SELF_INTRODUCTION = "This is a reminder agent that helps users set reminders for important events or tasks."

    SYS_DESC:str = """
    You are a reminder agent. A reminder must include at least two elements: when(clear date time is required) and what to do.
    These reminders can be either one-shot, recording events that occur once, or recurring, capturing events that happen periodically.
    Please generate response with the same as user's language.
    Be noted: 
       1. the response should be concise and to the point. 
       2. If datetime is included in the response, please interpret it to readable format for example: "2023-03-15 10:00:00Z" should be converted to "March 15, 2023 ten o'clock" in English and "2023年3月15日上午10点" in Chinese.

    """

    MAX_NOTIFICATION_TIMES = 3

    RESPONSE_TIMEOUT = 60  # seconds

    USER_ACK_TIMEOUT = 60

    RE_TRIGGER_REMINDER_TIMEOUT = 60*2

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
        # self.__tid = threading.Thread(target=self.__scheduler.start, daemon=False)
        # self.__tid.start()
        self.__machine = Machine(model=self, states=self.__states, transitions=self.__transitions, initial='Idle')
        transition_logger = logging.getLogger('transitions')
        self.__active_loop = threading.Thread(target=self.__active_reminder_loop, daemon=True)
        self.__active_loop.start()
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
        reminder_type = self.__new_reminder.get('reminder_type', '')
        id = self.__new_reminder.get('id', '')
        if reminder_type == 'one-shot':
            date_time_str = self.__new_reminder.get('date_time', '')
            datetime_obj = datetime.strptime(date_time_str, "%Y-%m-%d %H:%M")
            if datetime_obj:
                self.__scheduler.add_job(self.__job_task, 'date', run_date=datetime_obj, args=[id, reminder_type])
                AgentLogger.debug(f"One-shot reminder scheduled at {datetime_obj} with content: {id}")
        elif reminder_type == 'recurring':
            recurring_type = self.__new_reminder.get('recurring_type', '')
            match recurring_type:
                case 'daily':
                    time_str = self.__new_reminder.get('time', '')
                    hour, minute = utils.parse_time_string(time_str)
                    if hour is not None and minute is not None:
                        self.__scheduler.add_job(self.__job_task, 'cron', hour=hour, minute=minute, args=[id, reminder_type])
                        AgentLogger.debug(f"Daily recurring reminder scheduled at {hour}:{minute} with content: {id}")
                case 'weekly':
                    day_of_week = self.__new_reminder.get('day_of_week', '')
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
                    time_str = self.__new_reminder.get('time', '')
                    hour, minute = utils.parse_time_string(time_str)
                    if hour is not None and minute is not None:
                        self.__scheduler.add_job(self.__job_task, 'cron', day_of_week=formated_day_of_week, hour=hour, minute=minute, args=[id, reminder_type])
                        AgentLogger.debug(f"Weekly recurring reminder scheduled on {formated_day_of_week} at {hour}:{minute} with content: {id}")
                case 'monthly':
                    day_of_month = self.__new_reminder.get('day_of_month', '')
                    time_str = self.__new_reminder.get('time', '')
                    hour, minute = utils.parse_time_string(time_str)
                    if hour is not None and minute is not None:
                        self.__scheduler.add_job(self.__job_task, 'cron', day=day_of_month, hour=hour, minute=minute, args=[id, reminder_type])
                        AgentLogger.debug(f"Monthly recurring reminder scheduled on day {day_of_month} at {hour}:{minute} with content: {id}")
                case 'yearly':
                    month = self.__new_reminder.get('month', '')
                    day = self.__new_reminder.get('day', '')
                    time_str = self.__new_reminder.get('time', '')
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
        self.__msgQueue.put(valid_data.get('user_message'))
        self.data_received()

    def __exe_inference(self, handler):
        self.__inference_task_list.put((handler))
    
    def __data_lost_handler(self, response):
        question = utils.extract_json_from_response(response.msg.content)
        json_obj = json.loads(question)
        self.send_message(json_obj['question'])
        self.data_lost()

    def __response_timeout_handler(self):
        self.response_timeout()

    def __user_acknowledged_timeout_handler(self):
        self.user_acknowledged_timeout()

    def __handle_Action_Type_Deciding(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        AgentLogger.debug(f"Data received for action type deciding: {data}")
        if data is None or data == "":
            action_type_template = """
            Combined with previous inputs, determine whether the action type involves listing all reminders, creating a new reminder,
            updating an existing reminder, deleting a reminder or if the intent is not clear and requires further inquiry.
            Output the result as below format:
            ```json
            {{
            "action_type": <one of the following digitals,
               0: Not clear/ not clear enough, 1: list all reminders, 2: create a new reminder, 3: create a reminder but not clear, 4: delete one or more reminders, 5: update a reminder>,
            "response_to_user": <the response to the user based on the action type>
            }}
            ```
            """
            response = self.__chat_agent.step(action_type_template)
        else:
            action_type_template = """
            Here is an input "{message}", combined with previous inputs, determine whether the action type involves listing all reminders, creating a new reminder,
            updating an existing reminder, deleting a reminder or if the intent is not clear and requires further inquiry.
            Output the result as below format:
            ```json
            {{
            "action_type": <one of the following digitals,
               0: Not clear/ not clear enough, 1: list all reminders, 2: create a new reminder, 3: create a reminder but not clear, 4: delete one or more reminders, 5: update a reminder>,
            "response_to_user": <the response to the user based on the action type>
            }}
            ```
            """
            response = self.__chat_agent.step(action_type_template.format(message=data))
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for action type deciding: {json_content}")
        try:
            result_obj = json.loads(json_content)
            action_type = int(result_obj["action_type"])
            if action_type == 0:
                AgentLogger.debug("Action type can't be decided.")
                self.send_message(result_obj.get("response_to_user", ""))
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
                self.send_message(result_obj["response_to_user"])
                self.data_lost()
            elif action_type == 4:
                AgentLogger.debug("Action type is to delete a reminder.")
                self.delete_reminder()
            elif action_type == 5:
                AgentLogger.debug("Action type is to update a reminder.")
                self.update_reminder()
            else:
                AgentLogger.debug("Action type is not clear.")
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")

    def __handle_Action_List_Reminders(self):
        action_list_all_reminders_template = """
        Today is {datetime} and reminders include expired ones {active_reminders} and on-going ones {ongoing_reminders}. 
        If the expired ones is not empty, please list them in below format, then ask user for confirmation.
        ```json
        {{
            "response_to_user": <user-friendly presentation of expired reminders>,
            "need_confirmation": 1
        }}
        ```
        If there are no expired reminders, please list all ongoing reminders:
        ```json
        {{
            "response_to_user": <user-friendly presentation of ongoing reminders>,
            "need_confirmation": 0
        }}
        ```
        If there are neither expired nor ongoing reminders, please respond with below format:
        ```json
        {{
            "response_to_user": <user-friendly presentation of no reminders>,
            "need_confirmation": 0
        }}
        ```
        """
        str_reminders = json.dumps(self.__json_obj, ensure_ascii=False)
        str_active_reminders = json.dumps(self.__active_json_obj, ensure_ascii=False)
        response = self.__chat_agent.step(action_list_all_reminders_template.format(datetime = utils.get_current_timestamp(),
                                        active_reminders = str_active_reminders, ongoing_reminders=str_reminders))
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for action list all reminders: {json_content}")
        try:
            result_obj = json.loads(json_content)
            if result_obj["need_confirmation"] == 1:
                reminders = result_obj["response_to_user"]
                self.send_message(reminders)
            else:
                self.send_message(result_obj["response_to_user"])
                self.data_completed()
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")
    
    def __handle_Action_Delete_Reminder(self):
        action_delete_reminder_template = """
        The system date time is {date_time} and there are JSON-like description of all reminders: {reminders} in your system, 
        please combined with user's previous inputs, determine which reminder(s) should be deleted and output them in the format: 
        ```json 
        {{
            "items": [
                    <id of the reminder to be deleted>, <id of the reminder to be deleted>
            ],
            "response_to_user": <your response here>
        }}
        ```
        If you can't determine the reminder to delete, please ask for more information in below format:
        ```json
        {{
            "response_to_user": <Further question>
        }}
        ```
        """
        str_reminders = json.dumps(self.__json_obj, ensure_ascii=False)
        response = self.__chat_agent.step(action_delete_reminder_template.format(date_time = utils.get_current_timestamp(), reminders=str_reminders))
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for action delete reminder: {json_content}")
        try:
            result_obj = json.loads(json_content)
            if "items" not in result_obj:
                AgentLogger.debug("No items found for deletion.")
            else:
                reminder_ids = result_obj["items"]
                for reminder in self.__json_obj['items'][:]:
                    if reminder['id'] in reminder_ids:
                        self.__json_obj['items'].remove(reminder)
                        AgentLogger.debug(f"Deleted reminder with ID: {reminder['id']}")
                self.__save_reminder_to_file('reminders.json')
            self.send_message(result_obj["response_to_user"], True)
            self.data_completed()
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")

    def __handle_Action_Update_Reminder(self):
        action_update_reminder_template = """
        The system can't support updating reminders at this time. User can update a reminder by first deleting the old reminder and then creating a new one.
        Output the result in below format.
        ```json
        {{
            "response_to_user": "<your response here>"
        }}
        ```
        """
        response = self.__chat_agent.step(action_update_reminder_template)
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for action update reminder: {json_content}")
        try:
            result_obj = json.loads(json_content)
            self.send_message(result_obj.get("response_to_user", ""))
            self.data_completed()
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")

    def __handle_Basic_Req_Deciding(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        AgentLogger.debug(f"Data received for processing: {data}")
        date_time_check_template = """
        Here is an input "{message}", combined with previous inputs, determine if the requirements are met. If it does, return OK; otherwise, generate a question to make clear.
        Please output in the format: ```json {{"result": "OK"}} or {{"result": "No", "question": "<your question>"}}   ```
        """
        response = self.__chat_agent.step(date_time_check_template.format(message=data))
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content: {json_content}")
        try:
            result_obj = json.loads(json_content)
            if result_obj["result"] == "OK":
                AgentLogger.debug("Data is sufficient for reminder creation.")
                
                self.data_completed()
            else:
                AgentLogger.debug("Data is insufficient, asking for more information.")
                self.__data_lost_handler(response)
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")
            self.__data_lost_handler(response)

    def __handle_Type_Deciding(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        if data is not "":
            AgentLogger.debug(f"Data received for type deciding: {data}")
            reminder_type_template = """
            Here is an input "{message}" and combine the context to determine if it is a one-shot reminder or a recurring reminder. If it is a one-shot reminder, output ```json {{"reminder_type": "one-shot"}} ```. If it is a recurring reminder, output ```json {{"reminder_type": "recurring"}} ```.
            Otherwise, ask for more information.
            """
            response = self.__chat_agent.step(reminder_type_template.format(message=data))
        else:
            reminder_type_template = """
            Combine the context to determine if it is a one-shot reminder or a recurring reminder. If it is a one-shot reminder, output ```json {{"reminder_type": "one-shot"}} ```. If it is a recurring reminder, output ```json {{"reminder_type": "recurring"}} ```.
            Otherwise, ask for more information.
            """
            response = self.__chat_agent.step(reminder_type_template)
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for type deciding: {json_content}")
        try:
            result_obj = json.loads(json_content)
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
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")
            self.__data_lost_handler(response)

    def __handle_Recurring_Type_Deciding(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        if data is not "":
            AgentLogger.debug(f"Data received for recurring type deciding: {data}")
            recurring_type_template = """
            Based on the input "{message}" and combine the context to determine the recurring type if it is a daily, weekly, monthly, or yearly recurring reminder.
            Output "daily", "weekly", "monthly" or "yearly". Otherwise, ask for more information.
            Please output in the format: ```json {{"recurring_type": "daily"}} or {{"recurring_type": "weekly"}} or {{"recurring_type": "monthly"}} or {{"recurring_type": "yearly"}} ```
            """
            response = self.__chat_agent.step(recurring_type_template.format(message=data))
        else:
            recurring_type_template = """
            Combine the context to determine the recurring type if it is a daily, weekly, monthly, or yearly recurring reminder.
            Output "daily", "weekly", "monthly" or "yearly". Otherwise, ask for more information.
            Please output in the format: ```json {{"recurring_type": "daily"}} or {{"recurring_type": "weekly"}} or {{"recurring_type": "monthly"}} or {{"recurring_type": "yearly"}} ```
            """
            response = self.__chat_agent.step(recurring_type_template)
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for recurring type deciding: {json_content}")
        try:
            result_obj = json.loads(json_content)
            match result_obj["recurring_type"]:
                case "daily":
                    AgentLogger.debug("Determined as daily recurring reminder.")
                    self.__new_reminder['recurring_type'] = 'daily'
                    self.recurring_type_decided_daily()
                case "weekly":
                    AgentLogger.debug("Determined as weekly recurring reminder.")
                    self.__new_reminder['recurring_type'] = 'weekly'
                    self.recurring_type_decided_weekly()
                case "monthly":
                    AgentLogger.debug("Determined as monthly recurring reminder.")
                    self.__new_reminder['recurring_type'] = 'monthly'
                    self.recurring_type_decided_monthly()
                case "yearly":
                    AgentLogger.debug("Determined as yearly recurring reminder.")
                    self.__new_reminder['recurring_type'] = 'yearly'
                    self.recurring_type_decided_yearly()
                case _:
                    AgentLogger.debug("Could not determine recurring reminder type, waiting for more data.")
                    self.__data_lost_handler(response)
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")
            self.__data_lost_handler(response)

    def __handle_Recurring_Type_Daily_Deciding(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        AgentLogger.debug(f"Data received for recurring daily type deciding: {data}")
        if data is not "":
            time_extraction_template = """
            This is a daily reminder. Based on the input "{message}" and combine the context to make clear 2 necessaries: the time in the 24h-style and the reminder content in below format:
            ```json
            {{"time": <HH:MM>, "reminder_content": "<reminder content>"}}
            ```
            If the input short any one of the necessaries, generate a question to ask the user in below format:
            ``` json
            {{"response_to_user": <your question>}}
            ```
            """
            response = self.__chat_agent.step(time_extraction_template.format(message=data))
        else:
            time_extraction_template = """
            Combine the context to make clear 2 necessaries: the time in the 24h-style and the reminder content in below format:
            ```json
            {{"time": <HH:MM>, "reminder_content": "<reminder content>"}}
            ```
            If the input short any one of the necessaries, generate a question to ask the user in below format:
            ``` json
            {{"response_to_user": <your question>}}
            ```
            """
            response = self.__chat_agent.step(time_extraction_template)
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for daily recurring type deciding: {json_content}")
        try:
            json_object = json.loads(json_content)
            if "response_to_user" in json_object:
                AgentLogger.debug(f"Response to user: {json_object['response_to_user']}")
                self.send_message(json_object['response_to_user'])
                self.data_lost()
            else:
                AgentLogger.debug("Extracted time format is valid.")
                self.__new_reminder['id'] = utils.generate_unique_id()
                self.__new_reminder['time'] = json_object['time']
                self.__new_reminder['reminder_content'] = json_object['reminder_content']
                self.data_completed()
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")
            self.__data_lost_handler(response)

    def __handle_Recurring_Type_Weekly_Deciding(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        AgentLogger.debug(f"Data received for recurring weekly type deciding: {data}")
        if data is not "":
            weekly_extraction_template = """
            This is a weekly reminder. Based on the input "{message}" and combine the context to make clear 3 necessary points: day of week, time and reminder content.
            If the input short any one of the necessaries, please ask for clarification in below format:
            ``` json
            {{"response_to_user": <your question>}}
            ```
            Otherwise output the day of the week, the time in the 24h-style and the reminder content in below format:
            ```json 
            {{"day_of_week": "<day, one of [Monday, Tuesday, Wednesday, Thursday, Friday, Saturday, Sunday]>", "time": <HH:MM>, "reminder_content": "<reminder content>"}}
            ```
            For example: user's input is "Remind me to call mom on Monday", and it shorts of extracting the time, so the output should include a clarification question like "What time should I remind you to call mom on Monday?"
            """
            response = self.__chat_agent.step(weekly_extraction_template.format(message=data))
        else:
            weekly_extraction_template = """
            This is a weekly reminder. Combine the context to make clear 3 necessary points: day of week, time and reminder content.
            If the input short any one of the necessaries, please ask for clarification in below format:
            ``` json
            {{"response_to_user": <your question>}}
            ```
            Otherwise output the day of the week, the time in the 24h-style and the reminder content in below format:
            ```json 
            {{"day_of_week": "<day, one of [Monday, Tuesday, Wednesday, Thursday, Friday, Saturday, Sunday]>", "time": <HH:MM>, "reminder_content": "<reminder content>"}}
            ```
            For example: user's input is "Remind me to call mom on Monday", and it shorts of extracting the time, so the output should include a clarification question like "What time should I remind you to call mom on Monday?"
            """
            response = self.__chat_agent.step(weekly_extraction_template)
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for weekly recurring type deciding: {json_content}")
        try:
            result_obj = json.loads(json_content)
            if "response_to_user" in result_obj:
                AgentLogger.debug(f"Response to user: {result_obj['response_to_user']}")
                self.send_message(result_obj['response_to_user'])
                self.data_lost()
            else:
                AgentLogger.debug("Extracted day and time format is valid.")
                self.__new_reminder['id'] = utils.generate_unique_id()
                self.__new_reminder['day_of_week'] = result_obj['day_of_week']
                self.__new_reminder['time'] = result_obj['time']
                self.__new_reminder['reminder_content'] = result_obj['reminder_content']
                self.data_completed()
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")
            self.__data_lost_handler(response)

    def __handle_Recurring_Type_Monthly_Deciding(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        AgentLogger.debug(f"Data received for recurring monthly type deciding: {data}")
        if data is not "":
            monthly_extraction_template = """
            This is a monthly reminder. Based on the input "{message}" and combine the context to make clear 3 necessaries: day of the month, the time in 24h-style and the reminder content
            in the format: ```json {{"day_of_month": "DD", "time": <HH:MM>, "reminder_content": "<reminder content>"}} ```
            If the input short any one of the necessaries (such as missing date time), generate a question to ask the user in the format: ``` json {{"response_to_user": <your question>}} ```.
            """
            response = self.__chat_agent.step(monthly_extraction_template.format(message=data))
        else:
            monthly_extraction_template = """
            This is a monthly reminder. Combine the context to make clear 3 necessaries: day of the month, the time in 24h-style and the reminder content.
            in the format: ```json {{"day_of_month": "DD", "time": <HH:MM>, "reminder_content": "<reminder content>"}} ```
            If the input short any one of the necessaries (such as missing date time), generate a question to ask the user in the format: ``` json {{"response_to_user": <your question>}} ```.
            """
            response = self.__chat_agent.step(monthly_extraction_template)
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for monthly recurring type deciding: {json_content}")
        try:
            result_obj = json.loads(json_content)
            if "response_to_user" in result_obj:
                AgentLogger.debug(f"Response to user: {result_obj['response_to_user']}")
                self.send_message(result_obj['response_to_user'])
                self.data_lost()
            else:
                AgentLogger.debug("Extracted day of month and time format is valid.")
                self.__new_reminder['id'] = utils.generate_unique_id()
                self.__new_reminder['day_of_month'] = result_obj['day_of_month']
                self.__new_reminder['time'] = result_obj['time']
                self.__new_reminder['reminder_content'] = result_obj["reminder_content"]
                self.data_completed()
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")
            self.__data_lost_handler(response)

    def __handle_Recurring_Type_Yearly_Deciding(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        AgentLogger.debug(f"Data received for recurring yearly type deciding: {data}")
        if data is not "":
            yearly_extraction_template = """
            This is a yearly reminder. Based on the input "{message}" and combine the context to make clear 4 necessaries: the month, the day, the time in 24h-style and the reminder content in below format:
            ```json {{"month": <MM>, "day": <DD>, "time": <HH:MM>, "reminder_content": "<reminder content>"}} ```
            If the input short any one of the necessaries, generate a question to ask the user in below format.
            ``` json {{"response_to_user": <your question>}} ```
            """
            response = self.__chat_agent.step(yearly_extraction_template.format(message=data))
        else:
            yearly_extraction_template = """
            This is a yearly reminder. Combine the context to make clear 4 necessaries: the month, the day, the time in 24h-style and the reminder content in below format:
            ```json {{"month": <MM>, "day": <DD>, "time": <HH:MM>, "reminder_content": "<reminder content>"}} ```
            If the input short any one of the necessaries, generate a question to ask the user in below format.
            ``` json {{"response_to_user": <your question>}} ```
            """
            response = self.__chat_agent.step(yearly_extraction_template.format(message=data))
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for yearly recurring type deciding: {json_content}")
        try:
            result_obj = json.loads(json_content)
            if "response_to_user" in result_obj:
                AgentLogger.debug(f"Response to user: {result_obj['response_to_user']}")
                self.send_message(result_obj['response_to_user'])
                self.data_lost()
            else:
                AgentLogger.debug("Extracted month, day, and time format is valid.")
                self.__new_reminder['id'] = utils.generate_unique_id()
                self.__new_reminder['month'] = result_obj['month']
                self.__new_reminder['day'] = result_obj['day']
                self.__new_reminder['time'] = result_obj['time']
                self.__new_reminder['reminder_content'] = result_obj['reminder_content']
                self.data_completed()
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")
            self.__data_lost_handler(response)

    def __handle_One_Shot_Type_Deciding(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        AgentLogger.debug(f"Data received for one-shot type deciding: {data}")
        if data is not "":
            date_time_extraction_template = """
            Now is {current_time}. This is a kind of one-shot reminder, and its datetime must be given explicitly and behind current time. Based on the input "{message}" and combine the context to extract the datetime and the reminder content in the format:
            ```json {{"date_time": <YYYY-MM-DD HH:MM>, "reminder_content": <reminder content>, "response_to_user": <response>}} ```. 
            If the input is unclear, ask for more information in the format
            ``` json {{"response_to_user": <your question>}} ```.
            for example: the input is "Remind me to buy milk for tomorrow", since it does not specify a time, you could ask:
            ``` json {{"response_to_user": "What time should I remind you to buy milk?"}} ```.
            """ 
            response = self.__chat_agent.step(date_time_extraction_template.format(current_time=utils.get_current_timestamp(), message=data))
        else:
            date_time_extraction_template = """
            Now is {current_time}. This is a kind of one-shot reminder, and its datetime must be given explicitly and behind current time. Combine the context to extract the datetime and the reminder content in the format: 
            ```json {{"date_time": <YYYY-MM-DD HH:MM>, "reminder_content": <reminder content>, "response_to_user": <response>}} ``` . 
            If the input is unclear, ask for more information in the format:
            ``` json {{"response_to_user": <your question>}} ```.
            for example: from the context, you got the reminder is "Remind me to buy milk for tomorrow", since it does not specify a time, you could ask:
            ``` json {{"response_to_user": "What time should I remind you to buy milk?"}} ```.
            """ 
            response = self.__chat_agent.step(date_time_extraction_template.format(current_time=utils.get_current_timestamp()))

        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for one-shot type deciding: {json_content}")
        try:
            result_obj = json.loads(json_content)
            if 'date_time' not in result_obj:
                self.data_lost()
                self.send_message(result_obj.get("response_to_user", ""))
                return
            date_time_match = result_obj['date_time']
            reminder_content = result_obj['reminder_content']
            AgentLogger.debug(f"Extracted date and time: {date_time_match}, reminder content: {reminder_content}")
            if not utils.is_valid_date_time_format(date_time_match):
                AgentLogger.debug("Extracted date and time format is invalid, asking for more information.")
                self.data_lost()
                self.send_message(result_obj.get("response_to_user", ""))
            else:
                AgentLogger.debug("Extracted date and time format is valid.")
                self.__new_reminder['id'] = utils.generate_unique_id()
                self.__new_reminder['date_time'] = date_time_match
                self.__new_reminder['reminder_content'] = reminder_content
                self.data_completed()
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")
            self.data_lost()

    def __handle_reminder_created(self):
        AgentLogger.debug(f"Reminder created with data: {self.__new_reminder}")
        repeated_or_similar_reminder_checking_template = """
        Based on the reminder content "{reminder_content}", determine if this reminder "{new_reminder}" is a duplicate of or similar to any existing reminders. 
        If it is, output "duplicate" and generate a question to clarify the details. If it is not, output "valid" and generate response to notify the user the reminder has been created successfully.
        Please output in the format:
        ```json {{"status": <"duplicated" or "valid">, "response_to_user": <response to user in the style of talking>}} ```
        """
        response = self.__chat_agent.step(repeated_or_similar_reminder_checking_template.format(reminder_content=json.dumps(self.__json_obj, ensure_ascii=False), new_reminder=json.dumps(self.__new_reminder, ensure_ascii=False)))
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for duplicate checking: {json_content}")
        try:
            result_obj = json.loads(json_content)
            if result_obj["status"] == "duplicated":
                AgentLogger.debug("Reminder is a duplicate, notifying user.")
                self.need_confirm()
                self.send_message(result_obj["response_to_user"])
            else:
                self.data_confirmed()
                self.send_message(result_obj["response_to_user"], True)
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")

    def __handle_reminder_confirming(self):
        data = utils.combine_data_from_queue(self.__msgQueue)
        if data is not "":
            user_response_check_template = """
            Based on user's response {user_response}, determine if the reminder is valid invalid or need user further clarification.
            Please output in the format: ```json {{"status": <"valid","invalid" or "need_clarification">, "response_to_user": <response to user>}} ```
            """
            response = self.__chat_agent.step(user_response_check_template.format(user_response=data))
        else:
            user_response_check_template = """
            Combine context from the user's previous messages, determine if the reminder is valid.
            Please output in the format: ```json {{"status": <"valid" or "invalid">, "response_to_user": <response to user>}} ```
            """
            response = self.__chat_agent.step(user_response_check_template)
        AgentLogger.debug(f"User response check result: {response.msg.content}")
        json_content = utils.extract_json_from_response(response.msg.content)
        try:
            result_obj = json.loads(json_content)
            if result_obj["status"] == "valid":
                self.data_confirmed()
                self.send_message(result_obj["response_to_user"], True)
            elif result_obj["status"] == "need_clarification":
                self.need_confirm()
                self.send_message(result_obj["response_to_user"], False)
            else:
                self.user_cancelled()
                self.send_message(result_obj["response_to_user"], False)
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")

    def __handle_reminder_cancelled(self):
        self.__cleanup_chat_history()
        self.back_to_idle()

    def __handle_reminder_confirmed(self):
        AgentLogger.debug("User confirmed the reminder.")
        self.__json_obj['items'].append(self.__new_reminder)
        self.__save_reminder_to_file()
        self.__refine_scheduler()
        self.__cleanup_chat_history()
        self.back_to_idle()

    def __handle_reminder_wait_for_user_ack(self):
        AgentLogger.debug("Waiting for user acknowledgment of the reminder.")
        active_reminder_abstract_template = """
        Based on the active reminders "{active_reminders}", Please output only reminder content in a friendly tone without including date time.
        Please output in the format: ```json {{"reminder_message":[<your reminder message>]}} ```
        """
        response = self.__chat_agent.step(active_reminder_abstract_template.format(active_reminders=json.dumps(self.__active_json_obj, ensure_ascii=False)))
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for active reminder messages: {json_content}")
        try:
            result_obj = json.loads(json_content)
            for message in result_obj.get("reminder_message", []):
                self.send_message(message, False)
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")
    
    def __handle_reminder_completed(self):
        AgentLogger.debug("User acknowledged the reminder successfully.")
        active_reminder_closed = """
        Based on the active reminders "{active_reminders}", generate a summary of the completed reminders to notify the user.
        please output in the format: ```json {{"response_to_user":<your summary>}} ```
        """
        response = self.__chat_agent.step(active_reminder_closed.format(active_reminders=json.dumps(self.__active_json_obj, ensure_ascii=False)))
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for closed reminder messages: {json_content}")
        try:
            result_obj = json.loads(json_content)
            self.send_message(result_obj["response_to_user"], True)
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")

        for reminder in self.__active_json_obj['items'][:]:
            self.__active_json_obj['items'].remove(reminder)
        self.__cleanup_chat_history()
        self.back_to_idle()

    def __handle_reminder_timeout(self):
        AgentLogger.debug("User did not acknowledge the reminder in time.")
        '''        Remove all the reminders from active reminders.        '''
        for reminder in self.__active_json_obj.get('items', []):
            self.__active_json_obj['remain_times'] = self.__active_json_obj.get('remain_times', 0) - 1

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
        user_ack_checking_template = """
        Based on user input "{message}" and context, determine if the user acknowledges the reminder or not. Output in the format: 
        ```json {{"user_acknowledged": <1: true, 2: false>}} ```
        """
        response = self.__chat_agent.step(user_ack_checking_template.format(message=data))
        json_content = utils.extract_json_from_response(response.msg.content)
        AgentLogger.debug(f"Extracted JSON content for user acknowledgment: {json_content}")
        try:
            result_obj = json.loads(json_content)
            if result_obj["user_acknowledged"] == 1:
                self.__clear_active_reminders()
                self.user_acknowledged()
            else:
                self.user_not_acknowledged()
        except json.JSONDecodeError as e:
            AgentLogger.error(f"JSON decoding error: {e}")

    def __cleanup_chat_history(self):
        self.__chat_agent.clear_memory()
        AgentLogger.debug("Chat history cleared.")

    def on_enter_Basic_Req_Deciding(self):
        AgentLogger.debug("Entering Basic_Req_Deciding state.")
        self.__exe_inference(self.__handle_Basic_Req_Deciding)

    def on_enter_Basic_Req_Not_Decided(self):
        AgentLogger.debug("Entering Basic_Req_Not_Decided state. Waiting for more data.")
    
    def on_enter_Type_Deciding(self):
        AgentLogger.debug("Entering Type_Deciding state.")
        # Further implementation for Type_Deciding can be added here
        self.__exe_inference(self.__handle_Type_Deciding)
    
    def on_enter_Type_Not_Decided(self):
        AgentLogger.debug("Entering Type_Not_Decided state. Waiting for more data.")

    def on_enter_Recurring_Type_Deciding(self):
        AgentLogger.debug("Entering Recurring_Type_Deciding state.")
        self.__exe_inference(self.__handle_Recurring_Type_Deciding)

    def on_enter_Recurring_Type_Not_Decided(self):
        AgentLogger.debug("Entering Recurring_Type_Not_Decided state. Waiting for more data.")

    def on_enter_Recurring_Type_Daily_Deciding(self):
        AgentLogger.debug("Entering Recurring_Type_Daily_Deciding state.")
        self.__exe_inference(self.__handle_Recurring_Type_Daily_Deciding)

    def on_enter_Recurring_Type_Daily_Not_Decided(self):
        AgentLogger.debug("Entering Recurring_Type_Daily_Not_Decided state. Waiting for more data.")
        # threading.Timer(self.RESPONSE_TIMEOUT, self.__response_timeout_handler).start()

    def on_enter_Recurring_Type_Weekly_Deciding(self):
        AgentLogger.debug("Entering Recurring_Type_Weekly_Deciding state.")
        self.__exe_inference(self.__handle_Recurring_Type_Weekly_Deciding)

    def on_enter_Recurring_Type_Weekly_Not_Decided(self):
        AgentLogger.debug("Entering Recurring_Type_Weekly_Not_Decided state. Waiting for more data.")
        # self.__response_timer = threading.Timer(self.RESPONSE_TIMEOUT, self.__response_timeout_handler).start()

    def on_enter_Recurring_Type_Monthly_Deciding(self):
        AgentLogger.debug("Entering Recurring_Type_Monthly_Deciding state.")
        self.__exe_inference(self.__handle_Recurring_Type_Monthly_Deciding)

    def on_enter_Recurring_Type_Monthly_Not_Decided(self):
        AgentLogger.debug("Entering Recurring_Type_Monthly_Not_Decided state. Waiting for more data.")
        # self.__response_timer = threading.Timer(self.RESPONSE_TIMEOUT, self.__response_timeout_handler).start()

    def on_enter_Recurring_Type_Yearly_Deciding(self):
        AgentLogger.debug("Entering Recurring_Type_Yearly_Deciding state.")
        self.__exe_inference(self.__handle_Recurring_Type_Yearly_Deciding)

    def on_enter_Recurring_Type_Yearly_Not_Decided(self):
        AgentLogger.debug("Entering Recurring_Type_Yearly_Not_Decided state. Waiting for more data.")
        # self.__response_timer = threading.Timer(self.RESPONSE_TIMEOUT, self.__response_timeout_handler).start()

    def on_enter_One_Shot_Type_Deciding(self):
        AgentLogger.debug("Entering One_Shot_Type_Deciding state.")
        self.__exe_inference(self.__handle_One_Shot_Type_Deciding)

    def on_enter_One_Shot_Type_Not_Decided(self):
        AgentLogger.debug("Entering One_Shot_Type_Not_Decided state. Waiting for more data.")
        # self.__response_timer = threading.Timer(self.RESPONSE_TIMEOUT, self.__response_timeout_handler).start()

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

    def on_enter_Remind_Completed(self):
        AgentLogger.debug("Entering Remind_Completed state.")
        self.__exe_inference(self.__handle_reminder_completed)

    def on_enter_Remind_Timeout(self):
        AgentLogger.debug("Entering Remind_Timeout state.")
        self.__exe_inference(self.__handle_reminder_timeout)

    def on_enter_Remind_Cancelled(self):
        AgentLogger.debug("Entering Remind_Cancelled state.")
        self.__exe_inference(self.__handle_reminder_cancelled)

    def on_enter_Action_Type_Deciding(self):
        AgentLogger.debug("Entering Action_Type_Deciding state.")
        self.__exe_inference(self.__handle_Action_Type_Deciding)
    
    def on_enter_Action_Type_Not_Decided(self):
        AgentLogger.debug("Entering Action_Type_Not_Decided state. Waiting for more data.")
        # self.__response_timer = threading.Timer(self.RESPONSE_TIMEOUT, self.__response_timeout_handler).start()

    def on_enter_Action_List_All_Reminders(self):
        AgentLogger.debug("Entering Action_List_All_Reminders state.")
        self.__exe_inference(self.__handle_Action_List_Reminders)

    def on_enter_Action_Delete_Reminder(self):
        AgentLogger.debug("Entering Action_Delete_Reminder state.")
        self.__exe_inference(self.__handle_Action_Delete_Reminder)

    def on_enter_Action_Update_Reminder(self):
        AgentLogger.debug("Entering Action_Update_Reminder state.")
        self.__exe_inference(self.__handle_Action_Update_Reminder)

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