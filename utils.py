import re
import queue
import uuid
from datetime import datetime
import simpleaudio as sa

def abstract_info_from_response(response: str) -> str:
    """
    Abstract the information excluding the thinking process and the last period from the response string.

    Args:
        response (str): The response string containing the information.

    Returns:
        str: The abstracted information.
    """
    # Remove the thinking process part from the response
    abstracted_info = re.sub(r'<think>.*?</think>', ' ', response).strip()
    # Remove the last period from the abstracted information
    if abstracted_info.endswith('.'):
        abstracted_info = abstracted_info[:-1]
    return abstracted_info

def combine_data_from_queue(msg_queue: queue.Queue) -> str:
    """
    Combine all messages from the message queue into a single string.

    Args:
        msg_queue (queue.Queue): The message queue containing messages.

    Returns:
        str: The combined messages.
    """
    combined_messages = ""
    while not msg_queue.empty():
        message = msg_queue.get()
        combined_messages += message + ','
    return combined_messages[:-1] # Remove the trailing comma

def is_valid_time_format(time_str: str) -> bool:
    """
    Check if the given time string is in the valid 24-hour format "HH:MM".

    Args:
        time_str (str): The time string to check.

    Returns:
        bool: True if the time string is valid, False otherwise.
    """
    pattern = r'^(?:[01]\d|2[0-3]):[0-5]\d$'
    return bool(re.match(pattern, time_str))

def is_valid_day_time_format(day_time_str: str) -> bool:
    """
    Check if the given day and time string is in the valid format "Day HH:MM".

    Args:
        day_time_str (str): The day and time string to check.

    Returns:
        bool: True if the day and time string is valid, False otherwise.
    """
    pattern = r'^(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) (?:[01]\d|2[0-3]):[0-5]\d$'
    return bool(re.match(pattern, day_time_str))

def is_valid_day_of_month_time_format(day_time_str: str) -> bool:
    """
    Check if the given day of month and time string is in the valid format "DD HH:MM".

    Args:
        day_time_str (str): The day of month and time string to check.

    Returns:
        bool: True if the day of month and time string is valid, False otherwise.
    """
    pattern = r'^(0[1-9]|[12]\d|3[01]) (?:[01]\d|2[0-3]):[0-5]\d$'
    return bool(re.match(pattern, day_time_str))

def is_valid_month_day_time_format(month_day_time_str: str) -> bool:
    """
    Check if the given month, day, and time string is in the valid format "MM-DD HH:MM".

    Args:
        month_day_time_str (str): The month, day, and time string to check.

    Returns:
        bool: True if the month, day, and time string is valid, False otherwise.
    """
    pattern = r'^(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01]) (?:[01]\d|2[0-3]):[0-5]\d$'
    return bool(re.match(pattern, month_day_time_str))

def is_valid_date_time_format(date_time_str: str) -> bool:
    """
    Check if the given date and time string is in the valid format "YYYY-MM-DD HH:MM".

    Args:
        date_time_str (str): The date and time string to check.

    Returns:
        bool: True if the date and time string is valid, False otherwise.
    """
    pattern = r'^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01]) (?:[01]\d|2[0-3]):[0-5]\d$'
    return bool(re.match(pattern, date_time_str))

def extract_json_from_response(response: str) -> str:
    """
    Extract JSON content from the response string.

    Args:
        response (str): The response string containing JSON content.

    Returns:
        str: The extracted JSON content.
    """
    match = re.search(r'```json(.*?)```', response, re.DOTALL)
    return match.group(1).strip() if match else ""

def parse_time_string(time_str: str):
    """
    Parse a time string in the format "HH:MM" and return the hour and minute as integers.

    Args:
        time_str (str): The time string to parse.
    Returns:
        tuple: A tuple containing the hour and minute as integers.
    """
    try:
        hour, minute = map(int, time_str.split(':'))
        return hour, minute
    except ValueError:
        return None, None

def generate_unique_id() -> str:
    """
    Generate a unique identifier for a reminder.

    Returns:
        str: A unique identifier string.
    """
    return str(uuid.uuid4())

def get_current_timestamp() -> str:
    """
    Get the current timestamp in the format "YYYY-MM-DD HH:MM:SS".

    Returns:
        str: The current timestamp.
    """
    return datetime.now().strftime("%Y-%m-%d %H:%M")

def play_wav(file_path: str):
    """
    Play a WAV audio file.

    Args:
        file_path (str): The path to the WAV file.
    """
    try:
        wave_obj = sa.WaveObject.from_wave_file(file_path)
        wave_obj.play()
    except Exception as e:
        print(f"Error playing WAV file: {e}")

def remove_non_printable(text: str) -> str:
    return ''.join(ch for ch in text if ch.isprintable())