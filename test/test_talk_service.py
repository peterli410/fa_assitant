import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import urllib.parse

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

from talk_mcp_server import create_server
from talk_service import TalkService


class TalkServiceTests(unittest.TestCase):
    def setUp(self):
        self.service = TalkService()

    def test_web_search_parses_results_and_rejects_non_http_links(self):
        html = """
        <a class="result__a" href="https://example.com/article">Useful <b>result</b></a>
        <div class="result__snippet">A fresh <b>summary</b>.</div>
        <a class="result__a" href="javascript:alert(1)">Unsafe result</a>
        <div class="result__snippet">Should not expose a script URL.</div>
        """
        with patch.object(self.service, "_fetch_text", return_value=html) as fetch:
            result = self.service.search_web("latest topic", limit=2, region="us-en")
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["items"][0]["title"], "Useful result")
        self.assertEqual(result["items"][0]["snippet"], "A fresh summary.")
        self.assertEqual(result["items"][0]["source"], "example.com")
        self.assertEqual(result["items"][1]["url"], "")
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlparse(fetch.call_args.args[0]).query)["kl"], ["us-en"])

    def test_news_parses_metadata_and_strips_description_markup(self):
        feed = """<?xml version="1.0"?><rss><channel><item>
            <title>Latest &amp; useful</title><link>https://news.example/story</link>
            <description><![CDATA[<p>Short <b>summary</b></p>]]></description>
            <pubDate>Mon, 19 Oct 2026 10:00:00 GMT</pubDate>
            <source url="https://news.example">Example News</source>
        </item></channel></rss>"""
        with patch.object(self.service, "_fetch_text", return_value=feed):
            result = self.service.search_news("latest topic")
        self.assertEqual(result["items"][0]["title"], "Latest & useful")
        self.assertEqual(result["items"][0]["snippet"], "Short summary")
        self.assertEqual(result["items"][0]["source"], "Example News")
        self.assertTrue(result["items"][0]["published_at"])

    def test_location_search_filters_country_and_returns_disambiguation_fields(self):
        payload = {"results": [{
            "name": "Cambridge", "admin1": "Massachusetts", "country": "United States",
            "country_code": "US", "latitude": 42.37, "longitude": -71.11,
            "timezone": "America/New_York", "feature_code": "PPL",
        }]}
        with patch.object(self.service, "_fetch_text", return_value=json.dumps(payload)) as fetch:
            result = self.service.search_locations("Cambridge", country_code="us")
        self.assertEqual(result["items"][0]["admin1"], "Massachusetts")
        self.assertEqual(result["items"][0]["feature_code"], "PPL")
        params = urllib.parse.parse_qs(urllib.parse.urlparse(fetch.call_args.args[0]).query)
        self.assertEqual(params["countryCode"], ["US"])

    def test_weather_slices_requested_window_and_preserves_units(self):
        candidate = {
            "name": "Cambridge", "admin1": "Massachusetts", "admin2": "",
            "country": "United States", "country_code": "US", "latitude": 42.37,
            "longitude": -71.11, "timezone": "America/New_York",
        }
        forecast = {
            "current": {"temperature_2m": 12}, "current_units": {"temperature_2m": "°C"},
            "daily": {"time": ["2026-10-19", "2026-10-20", "2026-10-21"],
                      "temperature_2m_max": [18, 19, 20]},
            "daily_units": {"temperature_2m_max": "°C"},
        }
        with patch.object(self.service, "search_locations", return_value={"items": [candidate]}), \
                patch.object(self.service, "_fetch_text", return_value=json.dumps(forecast)) as fetch:
            result = self.service.get_weather("Cambridge", start_day_offset=1, forecast_days=2)
        self.assertEqual(result["daily"]["time"], ["2026-10-20", "2026-10-21"])
        self.assertEqual(result["daily_units"]["temperature_2m_max"], "°C")
        self.assertEqual(result["requested_window"], {"start_day_offset": 1, "forecast_days": 2})
        params = urllib.parse.parse_qs(urllib.parse.urlparse(fetch.call_args.args[0]).query)
        self.assertEqual(params["forecast_days"], ["3"])

    def test_weather_requires_location_clarification_and_bounds(self):
        candidates = [
            {"name": "Cambridge", "admin1": "England", "admin2": "", "country": "United Kingdom", "country_code": "GB"},
            {"name": "Cambridge", "admin1": "Massachusetts", "admin2": "", "country": "United States", "country_code": "US"},
        ]
        with patch.object(self.service, "search_locations", return_value={"items": candidates}):
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                self.service.get_weather("Cambridge")
            with self.assertRaisesRegex(ValueError, "administrative area"):
                self.service.get_weather("Cambridge", admin_area="Ontario")
        with self.assertRaises(ValueError):
            self.service.get_weather("Paris", start_day_offset=15, forecast_days=2)
        with self.assertRaises(ValueError):
            self.service.search_web(" ")
        with self.assertRaises(ValueError):
            self.service.search_news("news", limit=0)
        with self.assertRaises(ValueError):
            self.service.search_locations("Tokyo", country_code="not-a-code")

    def test_weather_prefers_unique_exact_capital_within_one_country(self):
        for name, province in [("上海", "上海市"), ("Shanghai", "Shanghai")]:
            with self.subTest(name=name):
                city = {
                    "name": name, "admin1": province, "admin2": "",
                    "country": "China", "country_code": "CN",
                    "latitude": 31.22222, "longitude": 121.45806, "feature_code": "PPLA",
                }
                village = {
                    **city, "admin1": "Yunnan", "latitude": 27.0741,
                    "longitude": 100.107, "feature_code": "PPL",
                }
                with patch.object(self.service, "search_locations", return_value={"items": [village, city]}), \
                        patch.object(self.service, "_fetch_text", return_value='{"daily": {}}') as fetch:
                    result = self.service.get_weather(name)
                    self.assertEqual(result["resolved_location"], city)
                    params = urllib.parse.parse_qs(urllib.parse.urlparse(fetch.call_args.args[0]).query)
                    self.assertEqual(params["latitude"], ["31.22222"])
                    self.assertEqual(params["longitude"], ["121.45806"])
                    result = self.service.get_weather(name, admin_area="Yunnan")
                    self.assertEqual(result["resolved_location"], village)

    def test_weather_does_not_guess_between_countries_or_capitals(self):
        city = {
            "name": "Example", "admin1": "Region", "admin2": "",
            "country": "China", "country_code": "CN", "feature_code": "PPLA",
        }
        cases = [
            [city, {**city, "country_code": "US", "feature_code": "PPL"}],
            [city, {**city, "admin1": "Other region"}],
            [{**city, "country_code": ""}, {**city, "country_code": "", "feature_code": "PPL"}],
            [{**city, "name": "Example City"}, {**city, "feature_code": "PPL"},
             {**city, "admin1": "Other region", "feature_code": "PPL"}],
        ]
        for candidates in cases:
            with self.subTest(candidates=candidates), \
                    patch.object(self.service, "search_locations", return_value={"items": candidates}), \
                    patch.object(self.service, "_fetch_text") as fetch:
                with self.assertRaisesRegex(ValueError, "ambiguous"):
                    self.service.get_weather("Example")
                fetch.assert_not_called()

    def test_current_context_includes_local_timezone(self):
        context = self.service.current_context()
        self.assertIn("T", context["now"])
        self.assertTrue(context["timezone"])


class TalkMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_weather_location_clarification_is_an_expected_tool_error(self):
        service = TalkService()
        server = create_server()
        context = Context(request_context=Mock(lifespan_context={"service": service}))
        candidate = {
            "name": "Cambridge", "admin1": "England", "admin2": "",
            "country": "United Kingdom", "country_code": "GB",
        }
        cases = [
            ([], {}, "No weather location"),
            ([candidate], {"admin_area": "Ontario"}, "administrative area"),
            ([candidate, {**candidate, "admin1": "Massachusetts", "country_code": "US"}],
             {}, "ambiguous"),
        ]
        for candidates, arguments, message in cases:
            with self.subTest(message=message), \
                    patch.object(service, "search_locations", return_value={"items": candidates}), \
                    patch.object(service, "_fetch_text") as fetch:
                with self.assertRaisesRegex(ToolError, message) as raised:
                    await server.call_tool("get_weather", {"location": "Cambridge", **arguments}, context)
                self.assertIs(type(raised.exception), ToolError)
                fetch.assert_not_called()

    async def test_weather_connection_failure_is_not_reported_as_location_clarification(self):
        service = TalkService()
        server = create_server()
        context = Context(request_context=Mock(lifespan_context={"service": service}))
        with patch.object(service, "search_locations", side_effect=TimeoutError("provider timed out")):
            with self.assertRaises(UnexpectedToolError) as raised:
                await server.call_tool("get_weather", {"location": "Shanghai"}, context)
        self.assertIsInstance(raised.exception.__cause__, TimeoutError)

    async def test_stdio_discovery_and_current_context_tool(self):
        with TemporaryDirectory() as directory:
            parameters = StdioServerParameters(
                command=sys.executable,
                args=[str(Path(__file__).resolve().parents[1] / "talk_mcp_server.py")],
            )
            async with stdio_client(parameters) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    self.assertEqual({tool.name for tool in tools.tools}, {
                        "get_current_context", "search_web", "search_news",
                        "search_locations", "get_weather",
                    })
                    result = await session.call_tool("get_current_context", {})
                    self.assertFalse(result.is_error)
                    self.assertIn("now", result.structured_content)


if __name__ == "__main__":
    unittest.main()