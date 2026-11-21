from datetime import datetime
from html import unescape
from html.parser import HTMLParser
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any


class WeatherLocationError(ValueError):
    """The weather location needs clarification from the user."""


def _clean_text(text: str) -> str:
    return re.sub(r"\s+([.,!?;:])", r"\1", " ".join(text.split()))


class _TextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data: str):
        self.parts.append(data)


class _DuckDuckGoResultParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.results = []
        self.in_title = False
        self.in_snippet = False
        self.current_link = ""
        self.current_title = []
        self.current_snippet = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        classes = attributes.get("class", "").split()
        if tag == "a" and "result__a" in classes:
            self._flush_result()
            self.in_title = True
            self.current_link = self._normalize_url(attributes.get("href", ""))
        elif tag in {"a", "div"} and "result__snippet" in classes:
            self.in_snippet = True

    def handle_endtag(self, tag):
        if tag == "a" and self.in_title:
            self.in_title = False
        elif tag in {"a", "div"} and self.in_snippet:
            self.in_snippet = False

    def handle_data(self, data: str):
        if self.in_title:
            self.current_title.append(data)
        elif self.in_snippet:
            self.current_snippet.append(data)

    def close(self):
        super().close()
        self._flush_result()

    def _flush_result(self):
        title = _clean_text(" ".join(self.current_title))
        if not title:
            return
        url = self.current_link
        self.results.append({
            "title": unescape(title),
            "snippet": unescape(_clean_text(" ".join(self.current_snippet))),
            "url": url,
            "source": urllib.parse.urlparse(url).netloc if url else "",
        })
        self.current_link = ""
        self.current_title = []
        self.current_snippet = []

    @staticmethod
    def _normalize_url(url: str) -> str:
        if not url:
            return ""
        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.netloc.endswith("duckduckgo.com") and query.get("uddg"):
            url = query["uddg"][0]
            parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return ""
        return url


class TalkService:
    USER_AGENT = "Mozilla/5.0 (compatible; FamilyDoorTalkAgent/1.0)"
    MAX_RESPONSE_BYTES = 2_000_000
    MAX_QUERY_LENGTH = 500

    def __init__(self, timeout: float = 10.0):
        if not 1 <= timeout <= 30:
            raise ValueError("timeout must be between 1 and 30 seconds.")
        self.timeout = timeout

    @staticmethod
    def current_context() -> dict[str, str]:
        now = datetime.now().astimezone()
        return {"now": now.isoformat(timespec="seconds"), "timezone": str(now.tzinfo)}

    def _fetch_text(self, url: str) -> str:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": self.USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            content_type = response.headers.get_content_charset() or "utf-8"
            body = response.read(self.MAX_RESPONSE_BYTES + 1)
        if len(body) > self.MAX_RESPONSE_BYTES:
            raise ValueError("Search provider response exceeded the size limit.")
        return body.decode(content_type, errors="replace")

    @classmethod
    def _validate_query(cls, query: str) -> str:
        query = query.strip()
        if not query:
            raise ValueError("query must not be blank.")
        if len(query) > cls.MAX_QUERY_LENGTH:
            raise ValueError(f"query must be at most {cls.MAX_QUERY_LENGTH} characters.")
        return query

    @staticmethod
    def _validate_limit(limit: int, maximum: int = 10) -> int:
        if not 1 <= limit <= maximum:
            raise ValueError(f"limit must be between 1 and {maximum}.")
        return limit

    def search_web(self, query: str, limit: int = 5, region: str = "") -> dict[str, Any]:
        query = self._validate_query(query)
        limit = self._validate_limit(limit)
        params = {"q": query}
        if region:
            if not re.fullmatch(r"[a-zA-Z]{2}-[a-zA-Z]{2}", region):
                raise ValueError("region must use a locale such as us-en or uk-en.")
            params["kl"] = region.lower()
        url = "https://duckduckgo.com/html/?" + urllib.parse.urlencode(params)
        parser = _DuckDuckGoResultParser()
        parser.feed(self._fetch_text(url))
        parser.close()
        return {"query": query, "items": parser.results[:limit]}

    def search_news(self, query: str, limit: int = 5) -> dict[str, Any]:
        query = self._validate_query(query)
        limit = self._validate_limit(limit)
        url = "https://www.bing.com/news/search?" + urllib.parse.urlencode(
            {"q": query, "format": "rss"}
        )
        root = ET.fromstring(self._fetch_text(url))
        items = []
        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            if not title:
                continue
            description_parser = _TextParser()
            description_parser.feed(item.findtext("description") or "")
            source_element = item.find("{*}source")
            source = (source_element.text or "").strip() if source_element is not None else ""
            if not source:
                source = urllib.parse.urlparse(link).netloc
            items.append({
                "title": unescape(title),
                "snippet": unescape(_clean_text(" ".join(description_parser.parts))),
                "url": link if urllib.parse.urlparse(link).scheme in {"http", "https"} else "",
                "source": source,
                "published_at": (item.findtext("pubDate") or "").strip(),
            })
            if len(items) >= limit:
                break
        return {"query": query, "items": items}

    def search_locations(
        self, query: str, limit: int = 5, language: str = "en", country_code: str = "",
    ) -> dict[str, Any]:
        query = self._validate_query(query)
        limit = self._validate_limit(limit)
        if not re.fullmatch(r"[a-zA-Z]{2,3}", language):
            raise ValueError("language must be a two- or three-letter language code.")
        params = {"name": query, "count": limit, "language": language.lower(), "format": "json"}
        if country_code:
            if not re.fullmatch(r"[a-zA-Z]{2}", country_code):
                raise ValueError("country_code must be an ISO 3166-1 alpha-2 code.")
            params["countryCode"] = country_code.upper()
        url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(params)
        data = json.loads(self._fetch_text(url))
        locations = []
        for result in data.get("results", [])[:limit]:
            locations.append({
                "name": result.get("name", ""),
                "admin1": result.get("admin1", ""),
                "admin2": result.get("admin2", ""),
                "country": result.get("country", ""),
                "country_code": result.get("country_code", ""),
                "latitude": result.get("latitude"),
                "longitude": result.get("longitude"),
                "timezone": result.get("timezone", ""),
                "feature_code": result.get("feature_code", ""),
            })
        return {"query": query, "items": locations}

    def get_weather(
        self,
        location: str,
        start_day_offset: int = 0,
        forecast_days: int = 1,
        language: str = "en",
        country_code: str = "",
        admin_area: str = "",
    ) -> dict[str, Any]:
        location = self._validate_query(location)
        if not 0 <= start_day_offset <= 15:
            raise ValueError("start_day_offset must be between 0 and 15 days.")
        if not 1 <= forecast_days <= 16 - start_day_offset:
            raise ValueError("forecast_days must fit within the 16-day forecast window.")
        candidates = self.search_locations(location, limit=10, language=language, country_code=country_code)["items"]
        if not candidates:
            raise WeatherLocationError(f"No weather location matched '{location}'. Search locations and clarify the place.")
        if admin_area:
            candidates = [item for item in candidates if admin_area.casefold() in
                          f"{item['admin1']} {item['admin2']}".casefold()]
            if not candidates:
                raise WeatherLocationError(f"No match for '{location}' in administrative area '{admin_area}'.")
        exact = [item for item in candidates if item["name"].casefold() == location.casefold()]
        countries = {item["country_code"] for item in exact}
        capitals = [
            item for item in exact if item.get("feature_code") in {"PPLC", "PPLA"}
        ] if len(countries) == 1 and "" not in countries else []
        if len(exact) == 1:
            resolved = exact[0]
        elif len(candidates) == 1:
            resolved = candidates[0]
        elif len(capitals) == 1:
            resolved = capitals[0]
        else:
            choices = [
                {key: item[key] for key in ("name", "admin1", "country", "country_code")}
                for item in (exact or candidates)[:5]
            ]
            raise WeatherLocationError(f"Location is ambiguous; ask the user to choose from: {json.dumps(choices, ensure_ascii=False)}")

        params = {
            "latitude": resolved["latitude"],
            "longitude": resolved["longitude"],
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max",
            "timezone": "auto",
            "forecast_days": start_day_offset + forecast_days,
        }
        url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)
        forecast = json.loads(self._fetch_text(url))
        daily = forecast.get("daily", {})
        selected = slice(start_day_offset, start_day_offset + forecast_days)
        forecast["daily"] = {key: values[selected] for key, values in daily.items() if isinstance(values, list)}
        forecast["resolved_location"] = resolved
        forecast["requested_window"] = {
            "start_day_offset": start_day_offset,
            "forecast_days": forecast_days,
        }
        return forecast