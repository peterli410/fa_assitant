from base_proxy import BaseProxy
from typing import Any
from camel.agents import ChatAgent
import utils
import queue
from logger_output import AgentLogger
import threading
import json
from datetime import datetime
import html
from html.parser import HTMLParser
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from control_msg_const import ControlMsgConst
from talk_agent_prompts import (
    CHAT_RESPONSE_TEMPLATE,
    GEOCODE_NAME_ENGLISH_TEMPLATE,
    GEOCODE_QUERY_TEMPLATE,
    GEOCODE_SELECT_TEMPLATE,
    INTENT_TEMPLATE,
    MEMORY_HANDOFF_TEMPLATE,
    SEARCH_RESPONSE_TEMPLATE,
    SYS_DESC,
    USER_LANGUAGE_RULE,
)


class _LocationClarificationNeeded(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class _WeatherRequestClarificationNeeded(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class _DuckDuckGoResultParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.results = []
        self.__in_title = False
        self.__in_snippet = False
        self.__current_link = ""
        self.__current_title = []
        self.__current_snippet = []

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        class_name = attrs_dict.get("class", "")
        if tag == "a" and "result__a" in class_name:
            self.__flush_result()
            self.__in_title = True
            self.__current_link = attrs_dict.get("href", "")
            self.__current_title = []
            self.__current_snippet = []
        elif tag in {"a", "div"} and "result__snippet" in class_name:
            self.__in_snippet = True

    def handle_endtag(self, tag):
        if tag == "a" and self.__in_title:
            self.__in_title = False
        elif tag in {"a", "div"} and self.__in_snippet:
            self.__in_snippet = False

    def handle_data(self, data):
        if self.__in_title:
            self.__current_title.append(data)
        elif self.__in_snippet:
            self.__current_snippet.append(data)

    def close(self):
        super().close()
        self.__flush_result()

    def __flush_result(self):
        title = html.unescape(" ".join(self.__current_title)).strip()
        if not title:
            return
        url = self.__normalize_url(self.__current_link)
        snippet = html.unescape(" ".join(self.__current_snippet)).strip()
        self.results.append(
            {
                "title": " ".join(title.split()),
                "snippet": " ".join(snippet.split()),
                "url": url,
                "source": urllib.parse.urlparse(url).netloc,
            }
        )
        self.__current_link = ""
        self.__current_title = []
        self.__current_snippet = []

    def __normalize_url(self, url: str) -> str:
        if not url:
            return ""
        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query)
        if "uddg" in query and query["uddg"]:
            return query["uddg"][0]
        return url


class TalkAgent(BaseProxy):
    NAME: str = "TalkAgent"
    SELF_INTRODUCTION = (
        "This is a talk agent that works as a general chat window. "
        "It answers public knowledge questions, creates writing, and searches internet or realtime information "
        "such as weather forecasts, latest news, current events, and other non-local facts. "
        "It does not read local saved memories; MemoryAgent handles local memory storage and retrieval."
    )
    SYS_DESC: str = SYS_DESC

    def init(self, model: Any = None):
        if model is None:
            raise ValueError("Model must be provided for TalkAgent initialization.")

        self.__chat_agent = ChatAgent(
            system_message=self.SYS_DESC,
            message_window_size=12,
            model=model,
            token_limit=8192,
        )
        self.register(self.SELF_INTRODUCTION, self.NAME)
        self.__msgQueue = queue.Queue()
        self.__inference_task_list = queue.Queue()
        self.__latest_user_message = ""
        self.__pending_weather_request = None
        self.__inference_executor = threading.Thread(target=self.__inference_loop, daemon=True)
        self.__inference_executor.start()

    def _handle_recv_msg(self, data: str):
        if data is None or data == "":
            return
        valid_data = json.loads(data)
        if valid_data.get("control_command") == ControlMsgConst.RESET_AGENTS:
            self.__handle_reset_control()
            return
        user_message = (valid_data.get("user_message") or "").strip()
        if not user_message:
            return
        self.__latest_user_message = user_message
        self.__msgQueue.put(user_message)
        self.__exe_inference(self.__handle_user_message)

    def __clear_queue(self, target_queue: queue.Queue):
        while not target_queue.empty():
            try:
                target_queue.get_nowait()
            except queue.Empty:
                break

    def __handle_reset_control(self):
        AgentLogger.debug("TalkAgent received reset control command.")
        self.__clear_queue(self.__msgQueue)
        self.__clear_queue(self.__inference_task_list)
        self.__latest_user_message = ""
        self.__pending_weather_request = None
        self.__chat_agent.clear_memory()

    def __inference_loop(self):
        while True:
            handler = self.__inference_task_list.get()
            try:
                handler()
            except Exception as e:
                AgentLogger.error(f"Error during talk inference execution: {e}")
                self.send_message(
                    self.__rewrite_in_user_language("Sorry, I hit a problem while answering that."),
                    conversation_state="closed",
                )

    def __exe_inference(self, handler):
        self.__inference_task_list.put(handler)

    def __now_string(self) -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def __pull_latest_user_message(self) -> str:
        data = (utils.combine_data_from_queue(self.__msgQueue) or "").strip()
        if data:
            self.__latest_user_message = data
        return data or self.__latest_user_message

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

    def __step_json_template(self, template: str, context: str, **format_kwargs) -> tuple[dict | None, Any]:
        response = self.__chat_agent.step(
            template.format(language_rule=USER_LANGUAGE_RULE, **format_kwargs)
        )
        return self.__load_json_from_response(response, context), response

    def __resolve_user_message(self, result_obj: dict | None, fallback_text: str) -> str:
        if result_obj is not None:
            value = str(result_obj.get("response_to_user", "")).strip()
            if value:
                return value
        return self.__rewrite_in_user_language(fallback_text)

    def __rewrite_in_user_language(self, message: str) -> str:
        user_request = (self.__latest_user_message or "").strip()
        if not user_request or not message:
            return message
        response = self.__chat_agent.step(
            f"""
            The user's latest request is:
            "{user_request}"

            Rewrite the following assistant message in the same language as the user's latest request.
            Keep the meaning unchanged. Be concise and natural.
            Render dates, times, temperatures, measurements, and ranges in natural readable speech for that language instead of raw machine-style formats.
            Output only the rewritten message, with no JSON and no extra explanation.

            Assistant message:
            "{message}"
            """
        )
        rewritten = (response.msg.content or "").strip().strip('"').strip()
        return rewritten or message

    def __fetch_text(self, url: str, timeout: int = 8) -> str:
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; FamilyDoorTalkAgent/1.0)",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            return response.read().decode(charset, errors="replace")

    def __search_web(self, query: str, limit: int = 5) -> list[dict]:
        query = (query or "").strip()
        if not query:
            return []
        url = "https://duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
        parser = _DuckDuckGoResultParser()
        parser.feed(self.__fetch_text(url))
        parser.close()
        return parser.results[:limit]

    def __search_news(self, query: str, limit: int = 5) -> list[dict]:
        query = (query or "").strip()
        if not query:
            return []
        url = "https://www.bing.com/news/search?" + urllib.parse.urlencode({"q": query, "format": "rss"})
        root = ET.fromstring(self.__fetch_text(url))
        results = []
        for item in root.findall(".//item")[:limit]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            description = re.sub(r"<[^>]+>", "", item.findtext("description") or "")
            source = (item.findtext("{*}source") or urllib.parse.urlparse(link).netloc).strip()
            if title:
                results.append(
                    {
                        "title": html.unescape(title),
                        "snippet": html.unescape(description),
                        "url": link,
                        "source": source,
                    }
                )
        return results

    def __looks_like_news_query(self, query: str, message: str) -> bool:
        text = f"{query} {message}".lower()
        return any(keyword in text for keyword in ["news", "headline", "headlines"])

    def __normalize_location_for_geocoding(self, location: str, message: str) -> dict:
        result_obj, _ = self.__step_json_template(
            GEOCODE_QUERY_TEMPLATE,
            "talk geocode query",
            message=message,
            location=location,
        )
        if result_obj is None:
            return {
                "city_name": location,
                "admin_area": "",
                "country_code": "",
                "language": "en",
                "response_to_user": "",
            }

        country_code = re.sub(r"[^A-Za-z]", "", str(result_obj.get("country_code", ""))).upper()
        if len(country_code) != 2:
            country_code = ""
        return {
            "city_name": str(result_obj.get("city_name", "")).strip(),
            "admin_area": str(result_obj.get("admin_area", "")).strip(),
            "country_code": country_code,
            "language": "en",
            "response_to_user": str(result_obj.get("response_to_user", "")).strip(),
        }

    def __ensure_english_city_name(self, city_name: str, location: str, message: str) -> str:
        city_name = (city_name or "").strip()
        if not city_name:
            return ""
        if city_name.isascii():
            return city_name

        result_obj, _ = self.__step_json_template(
            GEOCODE_NAME_ENGLISH_TEMPLATE,
            "talk geocode city translation",
            message=message,
            location=location,
            city_name=city_name,
        )
        translated_name = ""
        if result_obj is not None:
            translated_name = str(result_obj.get("city_name", "")).strip()
        if translated_name and translated_name.isascii():
            return translated_name

        raise _LocationClarificationNeeded(
            self.__resolve_user_message(
                result_obj,
                "I need the English city name to check weather. Which city should I use?",
            )
        )

    def __format_geocode_candidates(self, candidates: list[dict]) -> str:
        formatted = []
        for index, candidate in enumerate(candidates, start=1):
            formatted.append(
                {
                    "index": index,
                    "name": candidate.get("name", ""),
                    "admin1": candidate.get("admin1", ""),
                    "admin2": candidate.get("admin2", ""),
                    "admin3": candidate.get("admin3", ""),
                    "country": candidate.get("country", ""),
                    "country_code": candidate.get("country_code", ""),
                    "latitude": candidate.get("latitude"),
                    "longitude": candidate.get("longitude"),
                }
            )
        return json.dumps({"items": formatted}, ensure_ascii=False, indent=2)

    def __select_geocode_candidate(self, message: str, normalized_location: dict, candidates: list[dict]) -> dict:
        if len(candidates) == 1 and not normalized_location.get("admin_area"):
            return candidates[0]

        result_obj, _ = self.__step_json_template(
            GEOCODE_SELECT_TEMPLATE,
            "talk geocode selection",
            message=message,
            normalized_location=json.dumps(normalized_location, ensure_ascii=False, indent=2),
            candidate_locations=self.__format_geocode_candidates(candidates),
        )
        if result_obj is None:
            raise _LocationClarificationNeeded(
                self.__rewrite_in_user_language("I found several matching places. Which city, province or country do you mean?")
            )

        status = str(result_obj.get("status", "")).strip().lower()
        try:
            selected_index = int(result_obj.get("selected_index", 0) or 0)
        except (TypeError, ValueError):
            selected_index = 0
        if status == "match" and 1 <= selected_index <= len(candidates):
            return candidates[selected_index - 1]

        fallback = "I found several matching places. Which city, province or country do you mean?"
        raise _LocationClarificationNeeded(self.__resolve_user_message(result_obj, fallback))

    def __geocode_location(self, location: str, message: str) -> dict | None:
        normalized_location = self.__normalize_location_for_geocoding(location, message)
        city_name = normalized_location.get("city_name", "")
        if not city_name:
            raise _LocationClarificationNeeded(
                normalized_location.get("response_to_user")
                or self.__rewrite_in_user_language("Which city or place should I check the weather for?")
            )
        city_name = self.__ensure_english_city_name(city_name, location, message)

        params = {
            "name": city_name,
            "count": 10,
            "language": "en",
            "format": "json",
        }
        country_code = normalized_location.get("country_code", "")
        if country_code:
            params["countryCode"] = country_code

        url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(params)
        data = json.loads(self.__fetch_text(url))
        results = data.get("results") or []
        if not results:
            raise _LocationClarificationNeeded(
                self.__rewrite_in_user_language("I couldn't find that location. Could you give me the city and country?")
            )
        return self.__select_geocode_candidate(message, normalized_location, results)

    def __parse_int(self, value: Any, default: int) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    def __parse_bool_like(self, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        text = str(value or "").strip().lower()
        return text in {"true", "yes", "y", "1", "travel", "trip"}

    def __build_weather_request(self, result_obj: dict) -> dict:
        start_offset = self.__parse_int(result_obj.get("weather_start_day_offset", 0), 0)
        forecast_days = self.__parse_int(result_obj.get("forecast_days", 1), 1)
        if start_offset < 0 or forecast_days <= 0:
            raise _WeatherRequestClarificationNeeded(
                self.__resolve_user_message(
                    result_obj,
                    "I can check forecasts up to the next 16 days. Which day should I check?",
                )
            )
        if start_offset > 15:
            raise _WeatherRequestClarificationNeeded(
                self.__rewrite_in_user_language("I can check forecasts up to the next 16 days. Please give me a closer travel date.")
            )

        forecast_days = min(max(forecast_days, 1), 16 - start_offset)
        weather_use_case = str(result_obj.get("weather_use_case", "forecast")).strip().lower()
        wants_travel_advice = weather_use_case == "travel" or self.__parse_bool_like(result_obj.get("travel_advice"))
        return {
            "start_day_offset": start_offset,
            "forecast_days": forecast_days,
            "weather_use_case": "travel" if wants_travel_advice else "forecast",
            "travel_context": str(result_obj.get("travel_context", "")).strip(),
        }

    def __fetch_weather(self, location: str, weather_request: dict, message: str) -> dict:
        geocoded = self.__geocode_location(location, message)
        if not geocoded:
            raise ValueError(f"Location not found: {location}")

        days = min(
            max(
                int(weather_request.get("start_day_offset", 0))
                + int(weather_request.get("forecast_days", 1)),
                1,
            ),
            16,
        )
        url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(
            {
                "latitude": geocoded["latitude"],
                "longitude": geocoded["longitude"],
                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max",
                "timezone": "auto",
                "forecast_days": days,
            }
        )
        forecast = json.loads(self.__fetch_text(url))
        forecast["resolved_location"] = {
            "name": geocoded.get("name", location),
            "admin1": geocoded.get("admin1", ""),
            "country": geocoded.get("country", ""),
        }
        return forecast

    def __weather_code_text(self, code: int | str) -> str:
        try:
            code = int(code)
        except (TypeError, ValueError):
            return "unknown"
        weather_codes = {
            0: "clear sky",
            1: "mainly clear",
            2: "partly cloudy",
            3: "overcast",
            45: "fog",
            48: "depositing rime fog",
            51: "light drizzle",
            53: "moderate drizzle",
            55: "dense drizzle",
            61: "slight rain",
            63: "moderate rain",
            65: "heavy rain",
            71: "slight snow",
            73: "moderate snow",
            75: "heavy snow",
            80: "slight rain showers",
            81: "moderate rain showers",
            82: "violent rain showers",
            95: "thunderstorm",
            96: "thunderstorm with slight hail",
            99: "thunderstorm with heavy hail",
        }
        return weather_codes.get(code, "unknown")

    def __get_list_item(self, values: list, index: int, default: Any = "?") -> Any:
        return values[index] if index < len(values) else default

    def __as_float(self, value: Any) -> float | None:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def __build_travel_weather_advice(self, selected_days: list[dict], travel_context: str) -> str:
        rainy_days = [
            day for day in selected_days
            if self.__as_float(day["rain_probability"]) is not None
            and self.__as_float(day["rain_probability"]) >= 60
        ]
        stormy_days = [
            day for day in selected_days
            if any(word in day["weather"] for word in ["thunderstorm", "heavy rain", "violent rain"])
        ]
        hot_days = [
            day for day in selected_days
            if self.__as_float(day["max_temp"]) is not None
            and self.__as_float(day["max_temp"]) >= 32
        ]
        cold_days = [
            day for day in selected_days
            if self.__as_float(day["min_temp"]) is not None
            and self.__as_float(day["min_temp"]) <= 10
        ]
        windy_days = [
            day for day in selected_days
            if self.__as_float(day["wind_speed"]) is not None
            and self.__as_float(day["wind_speed"]) >= 35
        ]

        advice = []
        if stormy_days:
            advice.append("Consider flexible travel timing because storms or heavy rain are possible.")
        elif rainy_days:
            advice.append("Bring rain gear and allow extra time for transport.")
        if hot_days:
            advice.append("Plan sun protection, water, and lighter outdoor activities during the hottest hours.")
        if cold_days:
            advice.append("Bring a warm layer, especially for morning or evening plans.")
        if windy_days:
            advice.append("Watch for strong wind if you have ferry, hiking, cycling, or outdoor plans.")
        if not advice:
            advice.append("The forecast looks generally manageable for travel, but check again before departure.")

        if travel_context:
            advice.insert(0, f"For {travel_context}:")
        return "Travel suggestion: " + " ".join(advice)

    def __format_weather_response(self, weather: dict, weather_request: dict) -> str:
        location = weather.get("resolved_location", {})
        location_name = ", ".join(
            part for part in [location.get("name"), location.get("admin1"), location.get("country")] if part
        )
        current = weather.get("current", {})
        current_units = weather.get("current_units", {})
        daily = weather.get("daily", {})
        daily_units = weather.get("daily_units", {})
        start_offset = int(weather_request.get("start_day_offset", 0))
        forecast_days = int(weather_request.get("forecast_days", 1))
        end_offset = start_offset + forecast_days

        dates = daily.get("time", [])
        max_temps = daily.get("temperature_2m_max", [])
        min_temps = daily.get("temperature_2m_min", [])
        rain_prob = daily.get("precipitation_probability_max", [])
        codes = daily.get("weather_code", [])
        wind_speeds = daily.get("wind_speed_10m_max", [])

        selected_days = []
        for index in range(start_offset, min(end_offset, len(dates))):
            selected_days.append(
                {
                    "date": self.__get_list_item(dates, index),
                    "weather": self.__weather_code_text(self.__get_list_item(codes, index)),
                    "min_temp": self.__get_list_item(min_temps, index),
                    "max_temp": self.__get_list_item(max_temps, index),
                    "rain_probability": self.__get_list_item(rain_prob, index),
                    "wind_speed": self.__get_list_item(wind_speeds, index),
                }
            )

        if not selected_days:
            return f"I couldn't find forecast data for the requested dates in {location_name}."

        lines = [f"Weather for {location_name}:"]
        if start_offset == 0:
            lines.append(
                f"Now: {current.get('temperature_2m')} {current_units.get('temperature_2m', 'deg C')}, "
                f"feels like {current.get('apparent_temperature')} {current_units.get('apparent_temperature', 'deg C')}, "
                f"{self.__weather_code_text(current.get('weather_code'))}, humidity {current.get('relative_humidity_2m')}%, "
                f"wind {current.get('wind_speed_10m')} {current_units.get('wind_speed_10m', 'km/h')}."
            )

        temp_unit = daily_units.get("temperature_2m_max", "deg C")
        wind_unit = daily_units.get("wind_speed_10m_max", "km/h")
        for day in selected_days:
            lines.append(
                f"{day['date']}: {day['weather']}, "
                f"{day['min_temp']}-{day['max_temp']} {temp_unit}, "
                f"rain chance {day['rain_probability']}%, "
                f"max wind {day['wind_speed']} {wind_unit}."
            )

        if weather_request.get("weather_use_case") == "travel":
            lines.append(self.__build_travel_weather_advice(selected_days, weather_request.get("travel_context", "")))
        return "\n".join(lines)

    def __handle_weather(self, message: str, result_obj: dict):
        location = str(result_obj.get("weather_location", "")).strip()
        try:
            weather_request = self.__build_weather_request(result_obj)
        except _WeatherRequestClarificationNeeded as e:
            self.__pending_weather_request = {
                "message": message,
                "location": location,
                "weather_request": {
                    "start_day_offset": 0,
                    "forecast_days": 1,
                    "weather_use_case": "travel"
                    if str(result_obj.get("weather_use_case", "")).strip().lower() == "travel"
                    else "forecast",
                    "travel_context": str(result_obj.get("travel_context", "")).strip(),
                },
            }
            self.send_message(e.message, conversation_state="closed")
            return

        if not location:
            self.__pending_weather_request = {
                "message": message,
                "location": "",
                "weather_request": weather_request,
            }
            self.send_message(
                self.__resolve_user_message(result_obj, "Which city or place should I check the weather for?"),
                conversation_state="closed",
            )
            return
        try:
            weather = self.__fetch_weather(location, weather_request, message)
            self.__pending_weather_request = None
            self.send_message(
                self.__rewrite_in_user_language(self.__format_weather_response(weather, weather_request)),
                conversation_state="closed",
            )
        except _LocationClarificationNeeded as e:
            self.__pending_weather_request = {
                "message": message,
                "location": location,
                "weather_request": weather_request,
            }
            self.send_message(e.message, conversation_state="closed")
        except Exception as e:
            AgentLogger.error(f"Weather lookup failed: {e}")
            self.__pending_weather_request = None
            self.send_message(
                self.__rewrite_in_user_language("I couldn't fetch the live weather right now. Please try again later."),
                conversation_state="closed",
            )

    def __handle_web_search(self, message: str, result_obj: dict):
        query = str(result_obj.get("search_query", "")).strip() or message
        try:
            if self.__looks_like_news_query(query, message):
                search_results = self.__search_news(query)
            else:
                search_results = self.__search_web(query)
        except Exception as e:
            AgentLogger.error(f"Web search failed: {e}")
            self.send_message(
                self.__rewrite_in_user_language("I couldn't reach internet search right now, so I don't want to guess about current information."),
                conversation_state="closed",
            )
            return

        if not search_results:
            self.send_message(
                self.__rewrite_in_user_language("I couldn't find useful live search results for that."),
                conversation_state="closed",
            )
            return

        search_context = json.dumps({"items": search_results}, ensure_ascii=False, indent=2)
        response_obj, _ = self.__step_json_template(
            SEARCH_RESPONSE_TEMPLATE,
            "talk search response",
            current_time=self.__now_string(),
            message=message,
            search_query=query,
            search_results=search_context,
        )
        self.send_message(
            self.__resolve_user_message(response_obj, "I found some results, but couldn't summarize them clearly."),
            conversation_state="closed",
        )

    def __handle_chat(self, message: str):
        response_obj, _ = self.__step_json_template(
            CHAT_RESPONSE_TEMPLATE,
            "talk chat response",
            message=message,
        )
        self.send_message(
            self.__resolve_user_message(response_obj, "I'm not sure how to answer that yet."),
            conversation_state="closed",
        )

    def __handle_memory_request(self, message: str):
        response_obj, _ = self.__step_json_template(
            MEMORY_HANDOFF_TEMPLATE,
            "talk memory handoff",
            message=message,
        )
        self.send_message(
            self.__resolve_user_message(response_obj, "MemoryAgent handles saved local memories."),
            conversation_state="closed",
        )

    def __handle_user_message(self):
        message = self.__pull_latest_user_message()
        AgentLogger.debug(f"TalkAgent received user message: {message}")
        if self.__pending_weather_request is not None:
            pending = self.__pending_weather_request
            combined_message = f"{pending.get('message', '')}\nUser clarification: {message}"
            result_obj, _ = self.__step_json_template(
                INTENT_TEMPLATE,
                "talk pending weather intent",
                current_time=self.__now_string(),
                message=combined_message,
            )
            if result_obj is not None and str(result_obj.get("mode", "")).strip().lower() == "weather":
                self.__handle_weather(combined_message, result_obj)
            else:
                clarified_location = ", ".join(
                    part for part in [pending.get("location", ""), message] if part
                )
                weather_request = pending.get("weather_request", {})
                self.__handle_weather(
                    combined_message,
                    {
                        "weather_location": clarified_location,
                        "weather_start_day_offset": weather_request.get("start_day_offset", 0),
                        "forecast_days": weather_request.get("forecast_days", 1),
                        "weather_use_case": weather_request.get("weather_use_case", "forecast"),
                        "travel_context": weather_request.get("travel_context", ""),
                        "response_to_user": "",
                    },
                )
            return

        result_obj, _ = self.__step_json_template(
            INTENT_TEMPLATE,
            "talk intent",
            current_time=self.__now_string(),
            message=message,
        )
        if result_obj is None:
            self.__handle_chat(message)
            return

        mode = str(result_obj.get("mode", "chat")).strip().lower()
        if mode == "weather":
            self.__handle_weather(message, result_obj)
        elif mode == "web_search":
            self.__handle_web_search(message, result_obj)
        elif mode == "memory_request":
            self.__handle_memory_request(message)
        else:
            self.__handle_chat(message)


agent_model = TalkAgent()
