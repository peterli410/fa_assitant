import re
import queue
import uuid
from datetime import datetime, timedelta
import subprocess
from audio_play import request_priority_wav_playback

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
    if not response:
        return ""

    fenced_match = re.search(r"```json\s*(.*?)```", response, re.DOTALL | re.IGNORECASE)
    if fenced_match:
        return fenced_match.group(1).strip()

    start = response.find("{")
    end = response.rfind("}")
    if start != -1 and end != -1 and start < end:
        return response[start:end + 1].strip()

    return ""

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

def try_parse_relative_datetime(text: str, reference_time: datetime | None = None) -> str | None:
    """
    Parse simple relative time expressions such as "in 2 minutes" or "after 1 hour".

    Args:
        text (str): The source text.
        reference_time (datetime | None): The reference time.

    Returns:
        str | None: Parsed time in "YYYY-MM-DD HH:MM" format, or None if not found.
    """
    if not text:
        return None

    base_time = reference_time or datetime.now()
    normalized = text.lower()

    relative_pattern = re.search(
        r"\b(?:in|after)\s+(\d+)\s+"
        r"(minute|minutes|min|mins|hour|hours|day|days|week|weeks)\b",
        normalized,
    )
    if not relative_pattern:
        return None

    amount = int(relative_pattern.group(1))
    unit = relative_pattern.group(2)

    if unit in {"minute", "minutes", "min", "mins"}:
        target_time = base_time + timedelta(minutes=amount)
    elif unit in {"hour", "hours"}:
        target_time = base_time + timedelta(hours=amount)
    elif unit in {"day", "days"}:
        target_time = base_time + timedelta(days=amount)
    elif unit in {"week", "weeks"}:
        target_time = base_time + timedelta(weeks=amount)
    else:
        return None

    return target_time.strftime("%Y-%m-%d %H:%M")

def play_wav(file_path: str, priority: int = 0):
    """
    Play a WAV audio file.

    Args:
        file_path (str): The path to the WAV file.
    """
    if request_priority_wav_playback(file_path, priority):
        return

    # Fallback path when AudioPlay has not been initialized.
    paras = ["aplay", "-D", "plughw:Array,0"]
    paras.append(file_path)
    subprocess.run(paras)

def remove_non_printable(text: str) -> str:
    return ''.join(ch for ch in text if ch.isprintable())

def normalize_spoken_chinese_numbers(text: str, min_digits: int = 5) -> str:
    """
    Convert long spoken Chinese digit sequences into Arabic numerals.

    Examples:
        幺三八二零九四七零七 -> 1382094707
        一 三 八 二 零 九 四 七 零 七 -> 1382094707
    """
    if not text:
        return text

    digit_map = {
        "零": "0",
        "〇": "0",
        "○": "0",
        "Ｏ": "0",
        "o": "0",
        "O": "0",
        "一": "1",
        "二": "2",
        "两": "2",
        "三": "3",
        "四": "4",
        "五": "5",
        "六": "6",
        "七": "7",
        "八": "8",
        "九": "9",
        "幺": "1",
    }
    digit_chars = "".join(digit_map.keys())
    pattern = re.compile(rf"([{digit_chars}][{digit_chars}\s\-()（）]{{{max(min_digits - 1, 0)},}}[{digit_chars}])")

    def _replace(match: re.Match) -> str:
        raw = match.group(0)
        converted_digits = []
        for char in raw:
            if char in digit_map:
                converted_digits.append(digit_map[char])
        if len(converted_digits) < min_digits:
            return raw
        return "".join(converted_digits)

    return pattern.sub(_replace, text)

def normalize_phone_numbers_for_tts(text: str) -> str:
    """
    Rewrite phone-like number sequences so TTS reads them digit by digit.

    Examples:
        13800138000 -> 1 3 8 0 0 1 3 8 0 0 0
        +86 138-0013-8000 -> + 8 6 1 3 8 0 0 1 3 8 0 0 0
    """
    if not text:
        return text

    phone_pattern = re.compile(r'(?<!\d)(?:\+?\d[\d\-\s().]{5,}\d)(?!\d)')

    def _replace(match: re.Match) -> str:
        raw = match.group(0)
        digits = re.sub(r'\D', '', raw)
        if len(digits) < 7 or len(digits) > 15:
            return raw

        # Avoid rewriting common date-like expressions.
        if re.fullmatch(r'\d{4}-\d{1,2}-\d{1,2}', raw.strip()):
            return raw

        parts = []
        if raw.strip().startswith('+'):
            parts.append('+')
        parts.extend(list(digits))
        return ' '.join(parts)

    return phone_pattern.sub(_replace, text)

def prepare_text_for_tts(text: str) -> str:
    """
    Apply lightweight text normalization before sending text to TTS.
    """
    printable_text = remove_non_printable(text)
    return normalize_phone_numbers_for_tts(printable_text)
