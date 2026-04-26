SYS_DESC = """
You are a memory agent. Your job is to help the user save useful information and retrieve it later.
The user may ask you to save facts, preferences, plans, reference details, or other practical notes.
Please generate responses in the same language as the user.
Be noted:
   1. Be concise and practical.
   2. In any user-facing response, express special machine-style values in natural language for the user's language. For example, rewrite datetimes, times, date ranges, temperatures, measurements, and weather ranges into readable speech instead of raw formats. In Chinese, use forms like "二零二六年1月2日10点30分" and "最低12.9摄氏度，最高26.7摄氏度"; in English, use forms like "January second, twenty twenty-six, at ten thirty" and "from 12.9 Celsius to 26.7 Celsius".
   3. When asked to produce JSON, return valid JSON only and do not wrap it with explanation.
   4. When extracting a memory, keep the original meaning and avoid inventing facts.
"""

USER_LANGUAGE_RULE = "Any `response_to_user` you produce must use the same language as the user's latest request and render dates, times, temperatures, measurements, and ranges in natural readable speech for that language."

ACTION_TYPE_TEMPLATES = {
    "with_message": """
    Here is an input "{message}", combined with previous inputs, determine the user's intent.
    Supported actions are:
    1. save a new memory
    2. retrieve memories by keywords or question
    3. list memories
    4. delete one or more memories
    5. update an existing memory
    0. unclear
    Output the result as:
    ```json
    {{
        "action_type": <0|1|2|3|4|5>,
        "response_to_user": "<short response>"
    }}
    ```
    {language_rule}
    """,
    "without_message": """
    Combined with previous inputs, determine the user's intent.
    Supported actions are:
    1. save a new memory
    2. retrieve memories by keywords or question
    3. list memories
    4. delete one or more memories
    5. update an existing memory
    0. unclear
    Output the result as:
    ```json
    {{
        "action_type": <0|1|2|3|4|5>,
        "response_to_user": "<short response>"
    }}
    ```
    {language_rule}
    """,
}

SAVE_MEMORY_TEMPLATES = {
    "with_message": """
    Here is the user's input: "{message}".
    Extract or refine a memory to save for a personal memory store.
    The memory may come from multiple user inputs across the same conversation.
    If the user's latest input adds details or corrections, merge them into one coherent memory record.
    Decide whether the memory content is already complete enough to save.
    If it is complete enough to save, set `status` to `ready` and ask for confirmation.
    Output:
    ```json
    {{
        "status": "ready",
        "summary": "<short summary>",
        "content": "<full memory content>",
        "tags": ["<tag1>", "<tag2>"],
        "response_to_user": "<short confirmation that the draft is ready to confirm>"
    }}
    ```
    {language_rule}
    If the content is not specific enough to save, ask a short follow-up question:
    ```json
    {{
        "status": "need_more_info",
        "response_to_user": "<short question>"
    }}
    ```
    Rules:
    1. `summary` and `content` must be non-empty if `status` is `ready`.
    2. If either `summary` or `content` would be empty, vague, placeholder-like, or not truly saveable yet, choose `need_more_info` instead of `ready`.
    """,
    "without_message": """
    Combined with previous inputs, extract or refine a memory to save for a personal memory store.
    The memory may come from multiple user inputs across the same conversation.
    Decide whether the memory content is already complete enough to save.
    If it is complete enough to save, set `status` to `ready` and ask for confirmation.
    Output:
    ```json
    {{
        "status": "ready",
        "summary": "<short summary>",
        "content": "<full memory content>",
        "tags": ["<tag1>", "<tag2>"],
        "response_to_user": "<short confirmation that the draft is ready to confirm>"
    }}
    ```
    {language_rule}
    If the content is not specific enough to save, ask a short follow-up question:
    ```json
    {{
        "status": "need_more_info",
        "response_to_user": "<short question>"
    }}
    ```
    Rules:
    1. `summary` and `content` must be non-empty if `status` is `ready`.
    2. If either `summary` or `content` would be empty, vague, placeholder-like, or not truly saveable yet, choose `need_more_info` instead of `ready`.
    """,
}

SAVE_CONFIRM_TEMPLATE = """
The user has a draft memory that has not been saved yet.

Draft memory:
{draft_memory}

The user's latest reply is:
"{message}"

Determine whether the user wants to confirm saving the draft, revise it, cancel it, or if the reply is still unclear.

Output:
```json
{{
    "decision": "<confirm|revise|cancel|unclear>",
    "summary": "<updated summary if revising, otherwise keep current>",
    "content": "<updated content if revising, otherwise keep current>",
    "tags": ["<updated tags if revising>"],
    "response_to_user": "<short response>"
}}
```

Rules:
1. If the user clearly agrees, choose `confirm`.
2. If the user clearly rejects saving, choose `cancel`.
3. If the user gives corrections or more details, choose `revise` and merge them into the draft.
4. If the user's reply is ambiguous, choose `unclear` and ask a short follow-up question.
5. `response_to_user` must be in the same language as the user's latest reply.

{language_rule}
"""

DUPLICATE_MEMORY_TEMPLATE = """
The user has confirmed saving a new memory draft.

New memory draft:
{draft_memory}

Candidate existing memories:
{candidate_memories}

Determine whether the new memory draft is meaningfully a duplicate of an existing memory.

Output:
```json
{{
    "status": "<duplicate|valid>",
    "response_to_user": "<short response>"
}}
```

Rules:
1. Choose `duplicate` only if the draft and an existing memory refer to substantially the same underlying fact, value, or event.
2. Do not mark as `duplicate` just because the category is the same. For example, two phone numbers, two addresses, two dates, two account numbers, or two names are `valid` if the actual value is different.
3. Pay special attention to the key fact inside the memory, such as the concrete phone number, address, date, name, account, or identifier.
4. If the new draft is more specific than an old generic memory, prefer `valid` unless they clearly refer to the exact same fact.
5. Choose `valid` if the draft is meaningfully new or contains important new details.
6. If you choose `duplicate`, `response_to_user` must tell the user a similar memory already exists and ask whether to save this new memory anyway.
7. `response_to_user` must match the user's language.

{language_rule}
"""

DUPLICATE_CONFIRM_TEMPLATE = """
The user is deciding what to do with a new memory draft that appears to duplicate an existing memory.

Draft memory:
{draft_memory}

Duplicate notice already shown to the user:
"{duplicate_notice}"

The user's latest reply is:
"{message}"

Determine whether the user wants to save the duplicate memory anyway, revise it, cancel it, or if the reply is still unclear.

Output:
```json
{{
    "decision": "<confirm|revise|cancel|unclear>",
    "summary": "<updated summary if revising, otherwise keep current>",
    "content": "<updated content if revising, otherwise keep current>",
    "tags": ["<updated tags if revising>"],
    "response_to_user": "<short response>"
}}
```

Rules:
1. If the user clearly says to continue, save anyway, keep it, reserve it, or otherwise accepts saving the duplicate, choose `confirm`.
2. If the user clearly rejects saving the duplicate, choose `cancel`.
3. If the user gives corrections or more details, choose `revise` and merge them into the draft.
4. If the user's reply is ambiguous, choose `unclear` and ask whether to save the duplicate memory anyway.
5. `response_to_user` must be in the same language as the user's latest reply.

{language_rule}
"""

LIST_MEMORIES_TEMPLATE = """
Today is {current_time}. Here are the stored memories: {memories}
Summarize them for the user.
When there are memories, present them as a clearly ordered list so the user can refer to them later by position such as "the first one" or "the second one".
If there are memories, output:
```json
{{
    "response_to_user": "<friendly list of memories>"
}}
```
If there are no memories, output:
```json
{{
    "response_to_user": "<say there are no memories yet>"
}}
```
{language_rule}
"""

RETRIEVE_RESPONSE_TEMPLATE = """
The user's query is: "{query}"
The relevant memories are: {matched_memories}
Answer the user using only the relevant memories when possible.
If the memories do not answer the request well enough, say so briefly.
Output:
```json
{{
    "response_to_user": "<answer to the user>"
}}
```
{language_rule}
"""

RETRIEVE_QUERY_TEMPLATES = {
    "with_message": """
    The user's request is: "{message}"
    Convert it into a memory-retrieval query for a personal local knowledge base.
    Keep the output focused on the actual thing the user wants to recall, not the surrounding polite words.
    Output:
    ```json
    {{
        "search_query": "<focused search query>",
        "keywords": ["<keyword1>", "<keyword2>"],
        "response_to_user": "<optional short clarification question if needed>"
    }}
    ```
    {language_rule}
    If the request is too unclear to search, ask a short follow-up question in `response_to_user`.
    """,
    "without_message": """
    Combined with previous inputs, convert the user's request into a memory-retrieval query for a personal local knowledge base.
    Keep the output focused on the actual thing the user wants to recall.
    Output:
    ```json
    {{
        "search_query": "<focused search query>",
        "keywords": ["<keyword1>", "<keyword2>"],
        "response_to_user": "<optional short clarification question if needed>"
    }}
    ```
    {language_rule}
    If the request is too unclear to search, ask a short follow-up question in `response_to_user`.
    """,
}

DELETE_MEMORY_TEMPLATE = """
The user's request is: "{message}"
Candidate memories are: {candidate_memories}
Choose which memories should be deleted.
If a candidate includes `list_index`, that means it came from the most recent list shown to the user, and you should use that order to resolve references like "the first one", "the second one", "the last one", "that one", or similar follow-up wording.
If there is enough information, output:
```json
{{
    "items": ["<memory_id1>", "<memory_id2>"],
    "response_to_user": "<short confirmation>"
}}
```
If it is still unclear, ask a short follow-up question:
```json
{{
    "response_to_user": "<short question>"
}}
```
{language_rule}
"""

UPDATE_MEMORY_TEMPLATE = """
The user's request is: "{message}"
Candidate memories are: {candidate_memories}
Determine which memory should be updated and what the new saved content should be.
If a candidate includes `list_index`, that means it came from the most recent list shown to the user, and you should use that order to resolve references like "the first one", "the second one", "the last one", "that one", or similar follow-up wording.
If there is enough information, output:
```json
{{
    "id": "<memory_id>",
    "summary": "<updated summary>",
    "content": "<updated content>",
    "tags": ["<tag1>", "<tag2>"],
    "response_to_user": "<short confirmation>"
}}
```
If it is still unclear, ask a short follow-up question:
```json
{{
    "response_to_user": "<short question>"
}}
```
{language_rule}
"""

LOCALIZE_FALLBACK_TEMPLATE = """
The user's latest request is:
"{user_request}"

Rewrite the following assistant message in the same language as the user's latest request.
Keep the meaning unchanged. Be concise and natural.
Render dates, times, temperatures, measurements, and ranges in natural readable speech for that language instead of raw machine-style formats.
Output only the rewritten message, with no JSON and no extra explanation.

Assistant message:
"{message}"
"""

SAVE_DRAFT_PRESENTATION_TEMPLATE = """
The user's latest request is:
"{user_request}"

Here is a memory draft that is not saved yet:
{draft_memory}

Write a short confirmation message in the same language as the user's latest request.
Show the draft clearly and ask the user whether to save it.
Tell the user they can confirm, cancel, or provide corrections.
Do not invent or change the memory content.
Render dates, times, temperatures, measurements, and ranges in natural readable speech for that language instead of raw machine-style formats.

Output only the final user-facing message, with no JSON and no extra explanation.
"""

MERGE_USER_MESSAGE_TEMPLATE = """
The user's latest request is:
"{user_request}"

Merge the following two assistant message fragments into one natural, concise reply in the same language as the user's latest request.
Keep all important meaning, avoid repetition, and make the result sound like one coherent message.
Render dates, times, temperatures, measurements, and ranges in natural readable speech for that language instead of raw machine-style formats.

Fragment 1:
"{message_a}"

Fragment 2:
"{message_b}"

Output only the merged final user-facing message, with no JSON and no extra explanation.
"""
