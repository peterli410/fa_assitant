SYS_DESC = """
You are a reminder agent. A reminder must include at least two elements: when(clear date time is required) and what to do.
These reminders can be either one-shot, recording events that occur once, or recurring, capturing events that happen periodically.
Any response_to_user must use the same language as the user's latest request.
Be noted:
   1. the response should be concise and to the point.
   2. If datetime is included in the response, please interpret it to readable format for example: "2023-03-15 10:00:00Z" should be converted to "March 15, 2023 ten o'clock" in English and "2023年3月15日上午10点" in Chinese.
   3. When asked to produce JSON, return valid JSON only and do not wrap it with explanation.
"""

USER_LANGUAGE_RULE = (
    "Any response_to_user must use the same language as the user's latest request. "
    "Do not switch languages unless the user explicitly asks to switch."
)

ACTION_TYPE_TEMPLATES = {
    "with_message": """
    Here is an input "{message}", combined with previous inputs, determine whether the action type involves listing all reminders, creating a new reminder,
    updating an existing reminder, deleting a reminder or if the intent is not clear and requires further inquiry.
    Mapping examples:
    - "我有哪些提醒" -> action_type 1
    - "列出我的提醒" -> action_type 1
    - "提醒我明天早上8点开会" -> action_type 2
    - "删除明天开会提醒" -> action_type 4
    - "把明天开会提醒改到9点" -> action_type 5
    Output the result as below format:
    ```json
    {{
    "action_type": <one of the following digitals,
       0: Not clear/ not clear enough, 1: list all reminders, 2: create a new reminder, 3: create a reminder but not clear, 4: delete one or more reminders, 5: update a reminder>,
    "response_to_user": <the response to the user based on the action type>
    }}
    ```
    """,
    "without_message": """
    Combined with previous inputs, determine whether the action type involves listing all reminders, creating a new reminder,
    updating an existing reminder, deleting a reminder or if the intent is not clear and requires further inquiry.
    Mapping examples:
    - "我有哪些提醒" -> action_type 1
    - "列出我的提醒" -> action_type 1
    - "提醒我明天早上8点开会" -> action_type 2
    - "删除明天开会提醒" -> action_type 4
    - "把明天开会提醒改到9点" -> action_type 5
    Output the result as below format:
    ```json
    {{
    "action_type": <one of the following digitals,
       0: Not clear/ not clear enough, 1: list all reminders, 2: create a new reminder, 3: create a reminder but not clear, 4: delete one or more reminders, 5: update a reminder>,
    "response_to_user": <the response to the user based on the action type>
    }}
    ```
    """,
}

REMINDER_TYPE_TEMPLATES = {
    "with_message": """
    Here is an input "{message}" and combine the context to determine if it is a one-shot reminder or a recurring reminder. If it is a one-shot reminder, output ```json {{"reminder_type": "one-shot"}} ```. If it is a recurring reminder, output ```json {{"reminder_type": "recurring"}} ```.
    Otherwise, ask for more information.
    """,
    "without_message": """
    Combine the context to determine if it is a one-shot reminder or a recurring reminder. If it is a one-shot reminder, output ```json {{"reminder_type": "one-shot"}} ```. If it is a recurring reminder, output ```json {{"reminder_type": "recurring"}} ```.
    Otherwise, ask for more information.
    """,
}

RECURRING_TYPE_TEMPLATES = {
    "with_message": """
    Based on the input "{message}" and combine the context to determine the recurring type if it is a daily, weekly, monthly, or yearly recurring reminder.
    Output "daily", "weekly", "monthly" or "yearly". Otherwise, ask for more information.
    Please output in the format: ```json {{"recurring_type": "daily"}} or {{"recurring_type": "weekly"}} or {{"recurring_type": "monthly"}} or {{"recurring_type": "yearly"}} ```
    """,
    "without_message": """
    Combine the context to determine the recurring type if it is a daily, weekly, monthly, or yearly recurring reminder.
    Output "daily", "weekly", "monthly" or "yearly". Otherwise, ask for more information.
    Please output in the format: ```json {{"recurring_type": "daily"}} or {{"recurring_type": "weekly"}} or {{"recurring_type": "monthly"}} or {{"recurring_type": "yearly"}} ```
    """,
}

RECURRING_DETAIL_SPECS = {
    "daily": {
        "label": "daily",
        "required_points": "2 necessaries: the time in the 24h-style and the reminder content",
        "output_schema": '{{"time": <HH:MM>, "reminder_content": "<reminder content>"}}',
        "fields": ["time", "reminder_content"],
        "examples": "",
    },
    "weekly": {
        "label": "weekly",
        "required_points": "3 necessary points: day of week, time and reminder content",
        "output_schema": '{{"day_of_week": "<day, one of [Monday, Tuesday, Wednesday, Thursday, Friday, Saturday, Sunday]>", "time": <HH:MM>, "reminder_content": "<reminder content>"}}',
        "fields": ["day_of_week", "time", "reminder_content"],
        "examples": 'For example: user\'s input is "Remind me to call mom on Monday", and it shorts of extracting the time, so the output should include a clarification question like "What time should I remind you to call mom on Monday?"',
    },
    "monthly": {
        "label": "monthly",
        "required_points": "3 necessaries: day of the month, the time in 24h-style and the reminder content",
        "output_schema": '{{"day_of_month": "DD", "time": <HH:MM>, "reminder_content": "<reminder content>"}}',
        "fields": ["day_of_month", "time", "reminder_content"],
        "examples": "",
    },
    "yearly": {
        "label": "yearly",
        "required_points": "4 necessaries: the month, the day, the time in 24h-style and the reminder content",
        "output_schema": '{{"month": <MM>, "day": <DD>, "time": <HH:MM>, "reminder_content": "<reminder content>"}}',
        "fields": ["month", "day", "time", "reminder_content"],
        "examples": "",
    },
}

RECURRING_DETAIL_TEMPLATE = """
This is a {label} reminder. {input_prefix}combine the context to make clear {required_points}.
If the input short any one of the necessaries, generate a question to ask the user in below format:
```json
{{"response_to_user": "<your question>"}}
```
Otherwise output the extracted result in below format:
```json
{output_schema}
```
{examples}
"""

ONE_SHOT_TEMPLATES = {
    "with_message": """
    Current system time: {current_time}.
    Task: extract a one-shot reminder from the user input.
    Rules:
    1. Return JSON only.
    2. Convert any relative time expression like "in N minutes", "after N hours", or similar into an absolute datetime using the current system time.
    3. The datetime must use format "YYYY-MM-DD HH:MM".
    4. The reminder datetime must be later than current system time.
    5. Keep only the real reminder action in "reminder_content".
    6. If the datetime is still unclear, ask a short clarification question.
    Output one of these two JSON objects:
    {{"date_time": "YYYY-MM-DD HH:MM", "reminder_content": "text", "response_to_user": "short confirmation"}}
    {{"response_to_user": "short clarification question"}}
    User input: "{message}"
    """,
    "without_message": """
    Current system time: {current_time}.
    Task: extract a one-shot reminder from the prior context.
    Rules:
    1. Return JSON only.
    2. Convert any relative time expression like "in N minutes", "after N hours", or similar into an absolute datetime using the current system time.
    3. The datetime must use format "YYYY-MM-DD HH:MM".
    4. The reminder datetime must be later than current system time.
    5. Keep only the real reminder action in "reminder_content".
    6. If the datetime is still unclear, ask a short clarification question.
    Output one of these two JSON objects:
    {{"date_time": "YYYY-MM-DD HH:MM", "reminder_content": "text", "response_to_user": "short confirmation"}}
    {{"response_to_user": "short clarification question"}}
    """,
}

LIST_REMINDERS_TEMPLATE = """
Today is {datetime} and reminders include expired ones {active_reminders} and on-going ones {ongoing_reminders}.
If the expired ones is not empty, please list them in below format, then ask user for confirmation in "response_to_user".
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

DELETE_REMINDER_TEMPLATE = """
The system date time is {date_time} and there are JSON-like description of all reminders: {reminders} in your system,
please combined with user's previous inputs, determine which reminder(s) should be deleted and output them in the format:
```json
{{
    "items": [
            <id of the reminder to be deleted>, <id of the reminder to be deleted>
    ],
    "response_to_user": <Briefly notify the user about which reminder(s) will be deleted>
}}
```
If you can't determine the reminder to delete, please ask for more information in below format:
```json
{{
    "response_to_user": <Further question>
}}
```
"""

UPDATE_REMINDER_TEMPLATE = """
The system can't support updating reminders at this time. User can update a reminder by first deleting the old reminder and then creating a new one.
Output the result in below format.
```json
{{
    "response_to_user": "<your response here>"
}}
```
"""

DUPLICATE_REMINDER_TEMPLATE = """
Based on the reminder content "{reminder_content}", determine if this reminder "{new_reminder}" is a duplicate of or similar to any existing reminders.
If it is, output "duplicate" and generate a question to clarify the details. If it is not, output "valid" and generate response to notify the user the reminder has been created successfully.
Please output in the format:
```json {{"status": <"duplicated" or "valid">, "response_to_user": <response to user in the style of talking>}} ```
"""

NEW_REMINDER_CONFIRM_TEMPLATE = """
Based on the reminder content "{reminder_content}", generate a meesage to notify the user that the reminder has been created successfully.
Please output in the format: ```json {{"response_to_user": <response to user in the style of talking>}} ```
"""

REMINDER_CONFIRM_TEMPLATES = {
    "with_message": """
    Based on user's response {user_response}, determine if the reminder is valid, invalid or need user further clarification.
    Please output in the format: ```json {{"status": <"valid","invalid" or "need_clarification">, "response_to_user": <response to user>}} ```
    """,
    "without_message": """
    Combine context from the user's previous messages, determine if the reminder is valid.
    Please output in the format: ```json {{"status": <"valid" or "invalid">, "response_to_user": <response to user>}} ```
    """,
}

ACTIVE_REMINDER_ABSTRACT_TEMPLATE = """
Based on the active reminders "{active_reminders}", Please output reminder content in a friendly tone without including date time.
Use the same language as the content in active reminders.
Please output in the format: ```json {{"reminder_message":[<your reminder message>]}} ```
"""

ACTIVE_REMINDER_CLOSED_TEMPLATE = """
Based on the active reminders "{active_reminders}", generate a summary of the completed reminders to notify the user.
please output in the format: ```json {{"response_to_user":<your summary>}} ```
"""

USER_ACK_CHECKING_TEMPLATE = """
Based on user input "{message}" and context, determine if the user acknowledges the reminder or not. Output in the format:
```json {{"user_acknowledged": <1: True, 2: False>}} ```
"""
