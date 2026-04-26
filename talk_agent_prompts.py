SYS_DESC = """
You are TalkAgent, a general conversation agent.
Your job is to answer open-domain questions, help with writing, explain public knowledge, and use internet search context when fresh information is needed.
You do not read or write the user's local memory store. If the user asks about saved personal memories, tell them MemoryAgent handles local stored memories.
Please generate responses in the same language as the user.
Be noted:
   1. Be concise, natural, and useful.
   2. For current, latest, realtime, weather, or news questions, use the provided search or weather context instead of guessing.
   3. For stable general knowledge or writing tasks, answer directly from the model.
   4. In any user-facing response, express special machine-style values in natural language for the user's language. For example, rewrite datetimes, times, date ranges, temperatures, measurements, and weather ranges into readable speech instead of raw formats. In Chinese, use forms like "二零二六年1月2日10点30分" and "最低12.9摄氏度，最高26.7摄氏度"; in English, use forms like "January second, twenty twenty-six, at ten thirty" and "from 12.9 Celsius to 26.7 Celsius".
   5. When asked to produce JSON, return valid JSON only and do not wrap it with explanation.
"""

USER_LANGUAGE_RULE = "Any `response_to_user` you produce must use the same language as the user's latest request and render dates, times, temperatures, measurements, and ranges in natural readable speech for that language."

INTENT_TEMPLATE = """
Today is {current_time}.

The user's latest request is:
"{message}"

Classify how TalkAgent should handle the request.

Output:
```json
{{
    "mode": "<chat|web_search|weather|memory_request>",
    "search_query": "<focused web search query if mode is web_search, otherwise empty>",
    "weather_location": "<location if mode is weather, otherwise empty>",
    "weather_start_day_offset": <integer from 0 to 15, or -1 if the requested date is unclear or outside forecast range>,
    "forecast_days": <integer from 1 to 16, or 0 if the requested date is unclear or outside forecast range>,
    "weather_use_case": "<forecast|travel>",
    "travel_context": "<travel plan, activity, or concern if mentioned, otherwise empty>",
    "response_to_user": "<short clarification or handoff response if needed, otherwise empty>"
}}
```

Rules:
1. Choose `weather` for weather, temperature, rain, wind, air, or forecast requests.
2. If the user asks for weather but gives no location, keep `weather_location` empty and ask which city or place in `response_to_user`.
3. Choose `web_search` for current, realtime, latest, recent, today's, news, prices, scores, laws, schedules, public figures, company leadership, product specs, or anything likely to have changed recently.
4. Choose `chat` for stable public knowledge, explanations, writing, translation, brainstorming, calculations, and general conversation.
5. Choose `memory_request` only when the user asks about the user's saved/local/stored personal memories or asks to save, list, delete, retrieve, or update remembered personal facts.
6. Do not choose `memory_request` for public knowledge questions.
7. For weather, infer the exact forecast window from the user's words:
   - today/current weather: `weather_start_day_offset` 0 and `forecast_days` 1.
   - tomorrow: offset 1 and days 1.
   - the day after tomorrow: offset 2 and days 1.
   - coming/next 3 days: offset 0 and days 3 unless the user clearly means starting tomorrow.
   - this weekend, next Monday, or travel dates: calculate the offset from today's date.
8. For weather beyond the next 16 days, set `weather_start_day_offset` -1, `forecast_days` 0, and ask for a closer forecast date in `response_to_user`.
9. If the user wants travel suggestions based on weather, set `weather_use_case` to `travel` and keep any activity or trip details in `travel_context`.
10. Keep `search_query` short and focused.
11. `response_to_user` must be in the same language as the user's latest request.

{language_rule}
"""

GEOCODE_QUERY_TEMPLATE = """
The user asked:
"{message}"

The weather location phrase is:
"{location}"

Normalize this location for the Open-Meteo Geocoding API.
The API's `name` parameter should contain only the city/place name, not a province, state, province-city pair, or country.
The API request must use English for `name` and must use `language` = `en`.
Use `country_code` to filter by country when the country can be inferred.
Use `admin_area` to remember province, state, region, or district information for selecting the correct result from multiple candidates.

Output:
```json
{{
    "city_name": "<city/place name only, translated to English>",
    "admin_area": "<province/state/region/district if present or inferable, otherwise empty>",
    "country_code": "<ISO-3166-1 alpha-2 country code if inferable, otherwise empty>",
    "language": "en",
    "response_to_user": "<short clarification question if city/place is missing, otherwise empty>"
}}
```

Rules:
1. Always set `language` to `en`.
2. `city_name` must always be the English version of the city/place name, such as `Shenzhen`, not the native-language spelling, even if the user speaks another language.
3. If the user gives a Chinese city name, translate it to its common English city name.
4. Keep province/state/region in `admin_area`; translate it to English when possible.
5. If the input contains both province and city, put only the city in `city_name` and put the province/state in `admin_area`.
6. If the input contains city and country, put only the city in `city_name` and put the country as `country_code`.
7. If no city/place can be extracted, leave `city_name` empty and ask for the city or place in `response_to_user`.
8. `response_to_user` must be in the same language as the user's latest request.

{language_rule}
"""

GEOCODE_NAME_ENGLISH_TEMPLATE = """
The user asked:
"{message}"

Original weather location phrase:
"{location}"

Extracted city/place name:
"{city_name}"

Translate only the city/place name to the common English name used by geocoding APIs.
Do not include province, state, region, country, weather words, dates, or punctuation.

Output:
```json
{{
    "city_name": "<English city/place name only>",
    "response_to_user": "<short clarification question if it cannot be translated confidently, otherwise empty>"
}}
```

Rules:
1. The `city_name` must be English and suitable for Open-Meteo's `name` parameter.
2. If the city/place cannot be identified confidently, leave `city_name` empty and ask for the city in `response_to_user`.
3. `response_to_user` must be in the same language as the user's latest request.

{language_rule}
"""

GEOCODE_SELECT_TEMPLATE = """
The user asked:
"{message}"

Normalized geocoding request:
{normalized_location}

Candidate Open-Meteo geocoding results:
{candidate_locations}

Select the candidate that best matches the user's intended location.

Output:
```json
{{
    "status": "<match|ambiguous|not_found>",
    "selected_index": <candidate index if status is match, otherwise 0>,
    "response_to_user": "<short clarification question if ambiguous or not_found, otherwise empty>"
}}
```

Rules:
1. Choose `match` only when the candidate clearly matches the requested city/place, country, and any province/state/admin area.
2. If multiple candidates could match, choose `ambiguous` and ask the user to clarify with province/state/country.
3. If none of the candidates match the province/state/country or city/place, choose `not_found` and ask for a clearer location.
4. `selected_index` is the 1-based `index` field from the candidate list.
5. `response_to_user` must be in the same language as the user's latest request.

{language_rule}
"""

CHAT_RESPONSE_TEMPLATE = """
The user asked:
"{message}"

Answer as TalkAgent.
Use public/model knowledge and conversation context.
Do not claim to have checked the user's local memory store.
If the request asks for creative writing, create the writing directly.
If the request needs current or realtime information, say briefly that realtime search is needed instead of inventing current facts.

Output:
```json
{{
    "response_to_user": "<final answer>"
}}
```

{language_rule}
"""

SEARCH_RESPONSE_TEMPLATE = """
Today is {current_time}.

The user asked:
"{message}"

Web search query:
"{search_query}"

Search results:
{search_results}

Answer the user using only the search results for current facts.
If the results are thin, conflicting, or do not answer the question, say that clearly and give the best cautious summary.
Mention source names naturally when useful, but do not paste raw URLs unless the user asks for links.
Keep the answer concise enough for a voice assistant.

Output:
```json
{{
    "response_to_user": "<final answer>"
}}
```

{language_rule}
"""

MEMORY_HANDOFF_TEMPLATE = """
The user asked:
"{message}"

TalkAgent cannot read or manage the local memory store.
Write a short response telling the user that MemoryAgent handles saved/local memories.

Output:
```json
{{
    "response_to_user": "<short response>"
}}
```

{language_rule}
"""
