from base_proxy import BaseProxy
from typing import Any
from camel.agents import ChatAgent
import utils
from transitions import Machine, State
import queue
from logger_output import AgentLogger
import threading
import json
from datetime import datetime
import logging
import re
from control_msg_const import ControlMsgConst
from memory_agent_prompts import (
    ACTION_TYPE_TEMPLATES,
    DELETE_MEMORY_TEMPLATE,
    DUPLICATE_CONFIRM_TEMPLATE,
    DUPLICATE_MEMORY_TEMPLATE,
    LIST_MEMORIES_TEMPLATE,
    LOCALIZE_FALLBACK_TEMPLATE,
    MERGE_USER_MESSAGE_TEMPLATE,
    RETRIEVE_QUERY_TEMPLATES,
    RETRIEVE_RESPONSE_TEMPLATE,
    SAVE_CONFIRM_TEMPLATE,
    SAVE_DRAFT_PRESENTATION_TEMPLATE,
    SAVE_MEMORY_TEMPLATES,
    SYS_DESC,
    USER_LANGUAGE_RULE,
    UPDATE_MEMORY_TEMPLATE,
)


class MemoryAgent(BaseProxy):
    __states = [
        State(name="Idle", on_enter=["on_enter_Idle"]),
        State(name="Action_Type_Deciding", on_enter=["on_enter_Action_Type_Deciding"]),
        State(name="Action_Type_Waiting", on_enter=["on_enter_Action_Type_Waiting"]),
        State(name="Saving", on_enter=["on_enter_Saving"]),
        State(name="Saving_Waiting", on_enter=["on_enter_Saving_Waiting"]),
        State(name="Retrieving", on_enter=["on_enter_Retrieving"]),
        State(name="Retrieving_Waiting", on_enter=["on_enter_Retrieving_Waiting"]),
        State(name="Listing", on_enter=["on_enter_Listing"]),
        State(name="Deleting", on_enter=["on_enter_Deleting"]),
        State(name="Deleting_Waiting", on_enter=["on_enter_Deleting_Waiting"]),
        State(name="Updating", on_enter=["on_enter_Updating"]),
        State(name="Updating_Waiting", on_enter=["on_enter_Updating_Waiting"]),
    ]

    __transitions = [
        {"trigger": "data_received", "source": "Idle", "dest": "Action_Type_Deciding"},
        {"trigger": "data_lost", "source": "Action_Type_Deciding", "dest": "Action_Type_Waiting"},
        {"trigger": "data_received", "source": "Action_Type_Waiting", "dest": "Action_Type_Deciding"},
        {"trigger": "save_memory", "source": "Action_Type_Deciding", "dest": "Saving"},
        {"trigger": "retrieve_memory", "source": "Action_Type_Deciding", "dest": "Retrieving"},
        {"trigger": "list_memories", "source": "Action_Type_Deciding", "dest": "Listing"},
        {"trigger": "delete_memory", "source": "Action_Type_Deciding", "dest": "Deleting"},
        {"trigger": "update_memory", "source": "Action_Type_Deciding", "dest": "Updating"},
        {"trigger": "data_lost", "source": "Saving", "dest": "Saving_Waiting"},
        {"trigger": "data_received", "source": "Saving_Waiting", "dest": "Saving"},
        {"trigger": "data_lost", "source": "Retrieving", "dest": "Retrieving_Waiting"},
        {"trigger": "data_received", "source": "Retrieving_Waiting", "dest": "Retrieving"},
        {"trigger": "data_lost", "source": "Deleting", "dest": "Deleting_Waiting"},
        {"trigger": "data_received", "source": "Deleting_Waiting", "dest": "Deleting"},
        {"trigger": "data_lost", "source": "Updating", "dest": "Updating_Waiting"},
        {"trigger": "data_received", "source": "Updating_Waiting", "dest": "Updating"},
        {"trigger": "data_completed", "source": ["Saving", "Retrieving", "Listing", "Deleting", "Updating"], "dest": "Idle"},
        {"trigger": "force_idle", "source": "*", "dest": "Idle"},
    ]

    NAME: str = "MemoryAgent"
    SELF_INTRODUCTION = (
        "This is a memory agent that helps users save useful information, "
        "retrieve it later by keywords, and manage stored memories by listing, updating, or deleting them."
    )
    SYS_DESC: str = SYS_DESC

    def init(self, model: Any = None):
        if model is None:
            raise ValueError("Model must be provided for MemoryAgent initialization.")

        self.__chat_agent = ChatAgent(
            system_message=self.SYS_DESC,
            message_window_size=10,
            model=model,
            token_limit=8192,
        )
        self.register(self.SELF_INTRODUCTION, self.NAME)
        self.__msgQueue = queue.Queue()
        self.__inference_task_list = queue.Queue()
        self.__json_obj = self.__load_memories_from_file("memories.json")
        self.__latest_user_message = ""
        self.__active_request = ""
        self.__pending_memory_draft = None
        self.__pending_duplicate_confirmation = False
        self.__pending_duplicate_notice = ""
        self.__last_listed_memories = []
        self.__inference_executor = threading.Thread(target=self.__inference_loop, daemon=True)
        self.__inference_executor.start()
        self.__machine = Machine(model=self, states=self.__states, transitions=self.__transitions, initial="Idle")
        logging.getLogger("transitions").setLevel(logging.DEBUG)

    def __now_string(self) -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def __save_memories_to_file(self, file_path: str = "memories.json"):
        try:
            with open(file_path, "w") as file:
                json.dump(self.__json_obj, file, ensure_ascii=False, indent=4)
                AgentLogger.debug(f"Saved memory data: {self.__json_obj}")
        except Exception as e:
            AgentLogger.error(f"Failed to save memory data to {file_path}: {e}")

    def __load_memories_from_file(self, file_path: str):
        try:
            with open(file_path, "r") as file:
                data = json.load(file)
                if "items" not in data:
                    data = {"items": []}
                return data
        except Exception as e:
            AgentLogger.error(f"Failed to load memory data from {file_path}: {e}")
            return {"items": []}

    def __inference_loop(self):
        while True:
            handler = self.__inference_task_list.get()
            try:
                handler()
            except Exception as e:
                AgentLogger.error(f"Error during memory inference execution: {e}")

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
        self.data_received()

    def __clear_queue(self, target_queue: queue.Queue):
        while not target_queue.empty():
            try:
                target_queue.get_nowait()
            except queue.Empty:
                break

    def __handle_reset_control(self):
        AgentLogger.debug("MemoryAgent received reset control command.")
        self.__clear_queue(self.__msgQueue)
        self.__clear_queue(self.__inference_task_list)
        self.__latest_user_message = ""
        self.force_idle()

    def __exe_inference(self, handler):
        self.__inference_task_list.put(handler)

    def __data_lost_handler(self, response):
        result_obj = self.__load_json_from_response(response, "data lost handler")
        self.send_message(
            self.__resolve_user_message(
                result_obj,
                "Could you clarify what you want me to do with that memory?",
                "question",
            ),
            conversation_state="open",
        )
        self.data_lost()

    def __prompt_with_optional_message(self, base_template: str, data: str | None = None):
        prompt = base_template.format(
            message=data,
            language_rule=USER_LANGUAGE_RULE,
        ) if data else base_template.format(language_rule=USER_LANGUAGE_RULE)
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

    def __step_json_prompt(self, prompt: str, context: str) -> tuple[dict | None, Any]:
        response = self.__chat_agent.step(prompt)
        return self.__load_json_from_response(response, context), response

    def __step_json_template(self, template: str, context: str, **format_kwargs) -> tuple[dict | None, Any]:
        return self.__step_json_prompt(
            template.format(language_rule=USER_LANGUAGE_RULE, **format_kwargs),
            context,
        )

    def __rewrite_in_user_language(self, message: str) -> str:
        user_request = (self.__active_request or self.__latest_user_message or "").strip()
        if not user_request or not message:
            return message
        response = self.__chat_agent.step(
            LOCALIZE_FALLBACK_TEMPLATE.format(
                user_request=user_request,
                message=message,
            )
        )
        rewritten = (response.msg.content or "").strip().strip('"').strip()
        return rewritten or message

    def __resolve_user_message(self, result_obj: dict | None, fallback_text: str, *extra_keys: str) -> str:
        candidate_keys = ("response_to_user", *extra_keys)
        if result_obj is not None:
            for key in candidate_keys:
                value = str(result_obj.get(key, "")).strip()
                if value:
                    return value
        return self.__rewrite_in_user_language(fallback_text)

    def __merge_user_messages(self, message_a: str, message_b: str) -> str:
        message_a = (message_a or "").strip()
        message_b = (message_b or "").strip()
        if not message_a:
            return message_b
        if not message_b:
            return message_a

        user_request = (self.__active_request or self.__latest_user_message or "").strip()
        if not user_request:
            user_request = message_a
        response = self.__chat_agent.step(
            MERGE_USER_MESSAGE_TEMPLATE.format(
                user_request=user_request,
                message_a=message_a,
                message_b=message_b,
            )
        )
        merged_message = (response.msg.content or "").strip()
        return merged_message or f"{message_a}\n{message_b}"

    def __pull_latest_user_message(self) -> str:
        data = (utils.combine_data_from_queue(self.__msgQueue) or "").strip()
        if data:
            self.__latest_user_message = data
        return data

    def __get_latest_user_reply(self) -> str:
        latest_message = self.__pull_latest_user_message()
        if latest_message:
            return latest_message
        return (self.__latest_user_message or "").strip()

    def __set_active_request(self, request: str):
        request = (request or "").strip()
        if request:
            self.__active_request = request

    def __get_state_request(self, include_follow_up_context: bool = True) -> str:
        latest_message = self.__pull_latest_user_message()
        if latest_message:
            if include_follow_up_context and self.__active_request and latest_message != self.__active_request:
                merged_request = (
                    f"Original user request:\n{self.__active_request}\n\n"
                    f"Latest user follow-up:\n{latest_message}"
                )
                self.__active_request = merged_request
            else:
                self.__active_request = latest_message
        return (self.__active_request or self.__latest_user_message or "").strip()

    def __tokenize(self, text: str) -> list[str]:
        if not text:
            return []
        lowered = text.lower()
        tokens = re.findall(r"\w+", lowered, flags=re.UNICODE)

        east_asian_segments = re.findall(
            r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+",
            lowered,
        )
        for segment in east_asian_segments:
            if len(segment) == 1:
                tokens.append(segment)
                continue
            for i in range(len(segment)):
                tokens.append(segment[i])
            for i in range(len(segment) - 1):
                tokens.append(segment[i:i + 2])
        return list(dict.fromkeys(token for token in tokens if token))

    def __memory_search_text(self, memory: dict) -> str:
        parts = [
            memory.get("summary", ""),
            memory.get("content", ""),
            memory.get("source_text", ""),
            " ".join(memory.get("tags", [])),
        ]
        return " ".join(part for part in parts if part)

    def __score_memory(self, query_terms: list[str], memory: dict) -> int:
        score = 0
        haystack = self.__memory_search_text(memory).lower()
        if not query_terms or not haystack:
            return 0

        summary = memory.get("summary", "").lower()
        tags_text = " ".join(memory.get("tags", [])).lower()
        content = memory.get("content", "").lower()
        source_text = memory.get("source_text", "").lower()

        for token in query_terms:
            if token in haystack:
                score += 2
            if token in summary:
                score += 5
            if token in tags_text:
                score += 4
            if token in content:
                score += 2
            if token in source_text:
                score += 1

        return score

    def __build_search_terms(self, search_query: str, keywords: list[str]) -> list[str]:
        terms = []
        for item in [search_query, *keywords]:
            if not item:
                continue
            item_text = str(item).strip().lower()
            if item_text:
                terms.append(item_text)
                terms.extend(self.__tokenize(item_text))
        return list(dict.fromkeys(term for term in terms if term))

    def __find_candidate_memories(self, query_terms: list[str], top_k: int = 5) -> list[dict]:
        scored = []
        for memory in self.__json_obj.get("items", []):
            score = self.__score_memory(query_terms, memory)
            if score > 0:
                scored.append((score, memory))
        scored.sort(key=lambda item: (item[0], item[1].get("updated_at", "")), reverse=True)
        return [item[1] for item in scored[:top_k]]

    def __format_candidate_memories(self, memories: list[dict]) -> str:
        candidates = []
        for memory in memories:
            candidate = {
                "id": memory.get("id"),
                "summary": memory.get("summary", ""),
                "content": memory.get("content", ""),
                "tags": memory.get("tags", []),
                "updated_at": memory.get("updated_at", ""),
                "source_text": memory.get("source_text", ""),
            }
            if "list_index" in memory:
                candidate["list_index"] = memory.get("list_index")
            candidates.append(candidate)
        return json.dumps({"items": candidates}, ensure_ascii=False)

    def __merge_candidate_memories(self, *memory_groups: list[dict], limit: int = 8) -> list[dict]:
        merged = []
        seen_ids = set()
        for group in memory_groups:
            for memory in group:
                memory_id = memory.get("id")
                if not memory_id or memory_id in seen_ids:
                    continue
                merged.append(memory)
                seen_ids.add(memory_id)
                if len(merged) >= limit:
                    return merged
        return merged

    def __normalize_tags(self, tags: Any) -> list[str]:
        if not isinstance(tags, list):
            return []
        normalized = []
        for tag in tags:
            tag_text = str(tag).strip()
            if tag_text and tag_text not in normalized:
                normalized.append(tag_text)
        return normalized

    def __extract_retrieval_query(self, data: str) -> tuple[str, list[str], str]:
        response = self.__prompt_with_optional_message(
            RETRIEVE_QUERY_TEMPLATES["with_message"] if data else RETRIEVE_QUERY_TEMPLATES["without_message"],
            data,
        )
        result_obj = self.__load_json_from_response(response, "memory retrieval query")
        if result_obj is None:
            return (data or "").strip(), [], ""

        search_query = str(result_obj.get("search_query", data or "")).strip()
        keywords = self.__normalize_tags(result_obj.get("keywords", []))
        follow_up = str(result_obj.get("response_to_user", "")).strip()
        return search_query, keywords, follow_up

    def __touch_memories(self, memories: list[dict]):
        now = self.__now_string()
        changed = False
        for memory in memories:
            if memory.get("last_accessed_at") != now:
                memory["last_accessed_at"] = now
                changed = True
        if changed:
            self.__save_memories_to_file()

    def __clear_pending_memory_draft(self):
        self.__pending_memory_draft = None
        self.__pending_duplicate_confirmation = False
        self.__pending_duplicate_notice = ""

    def __normalize_memory_number_fields(self, memory_like: dict) -> dict:
        normalized = dict(memory_like)
        for key in ["summary", "content", "source_text"]:
            normalized[key] = utils.normalize_spoken_chinese_numbers(str(normalized.get(key, "")).strip())
        normalized["tags"] = [
            utils.normalize_spoken_chinese_numbers(str(tag).strip())
            for tag in self.__normalize_tags(normalized.get("tags", []))
        ]
        return normalized

    def __set_last_listed_memories(self, memories: list[dict]):
        indexed_memories = []
        for index, memory in enumerate(memories, start=1):
            memory_copy = dict(memory)
            memory_copy["list_index"] = index
            indexed_memories.append(memory_copy)
        self.__last_listed_memories = indexed_memories

    def __clear_last_listed_memories(self):
        self.__last_listed_memories = []

    def __remove_from_last_listed_memories(self, target_ids: set[str]):
        remaining = [
            memory for memory in self.__last_listed_memories
            if memory.get("id") not in target_ids
        ]
        self.__set_last_listed_memories(remaining) if remaining else self.__clear_last_listed_memories()

    def __update_last_listed_memory(self, updated_memory: dict):
        if not self.__last_listed_memories:
            return
        updated = False
        for memory in self.__last_listed_memories:
            if memory.get("id") == updated_memory.get("id"):
                memory["summary"] = updated_memory.get("summary", memory.get("summary", ""))
                memory["content"] = updated_memory.get("content", memory.get("content", ""))
                memory["tags"] = updated_memory.get("tags", memory.get("tags", []))
                memory["updated_at"] = updated_memory.get("updated_at", memory.get("updated_at", ""))
                updated = True
                break
        if updated:
            self.__set_last_listed_memories(self.__last_listed_memories)

    def __format_memory_draft_for_model(self, draft: dict) -> str:
        normalized_draft = self.__normalize_memory_number_fields(draft)
        return json.dumps(
            {
                "summary": normalized_draft.get("summary", ""),
                "content": normalized_draft.get("content", ""),
                "tags": normalized_draft.get("tags", []),
                "source_text": normalized_draft.get("source_text", ""),
            },
            ensure_ascii=False,
            indent=2,
        )

    def __present_memory_draft_to_user(self, draft: dict, prompt_text: str | None = None) -> str:
        user_request = (self.__active_request or self.__latest_user_message or "").strip()
        if not user_request:
            user_request = "Please present this memory draft to the user."
        response = self.__chat_agent.step(
            SAVE_DRAFT_PRESENTATION_TEMPLATE.format(
                user_request=user_request,
                draft_memory=self.__format_memory_draft_for_model(draft),
            )
        )
        draft_message = (response.msg.content or "").strip()
        if draft_message:
            if prompt_text:
                return self.__merge_user_messages(draft_message, prompt_text)
            return draft_message

        parts = [part for part in [prompt_text, self.__rewrite_in_user_language(
            "Please confirm whether I should save this memory. You can reply yes, no, or tell me what to change."
        )] if part]
        return "\n".join(parts)

    def __save_memory_record(self, draft: dict):
        draft = self.__normalize_memory_number_fields(draft)
        summary = draft.get("summary", "").strip()
        content = draft.get("content", "").strip()
        now = self.__now_string()
        memory_obj = {
            "id": utils.generate_unique_id(),
            "summary": summary,
            "content": content,
            "tags": self.__normalize_tags(draft.get("tags", [])),
            "source_text": draft.get("source_text", content),
            "created_at": now,
            "updated_at": now,
            "last_accessed_at": now,
        }
        AgentLogger.debug(f"Saving memory record: {memory_obj}")
        self.__json_obj["items"].append(memory_obj)
        self.__save_memories_to_file()

    def __check_duplicate_memory_with_model(self, draft: dict) -> tuple[bool, str]:
        query_terms = self.__build_search_terms(
            f"{draft.get('summary', '')} {draft.get('content', '')}",
            self.__normalize_tags(draft.get("tags", [])),
        )
        candidates = self.__find_candidate_memories(query_terms, top_k=5)
        if not candidates:
            return False, ""

        result_obj, _ = self.__step_json_template(
            DUPLICATE_MEMORY_TEMPLATE,
            "memory duplicate checking",
            draft_memory=self.__format_memory_draft_for_model(draft),
            candidate_memories=self.__format_candidate_memories(candidates),
        )
        if result_obj is None:
            return False, ""
        status = str(result_obj.get("status", "")).strip().lower()
        response_to_user = str(result_obj.get("response_to_user", "")).strip()
        return status == "duplicate", response_to_user

    def __ask_user_to_confirm_memory_draft(self, draft: dict, prompt_text: str | None = None):
        self.send_message(
            self.__present_memory_draft_to_user(draft, prompt_text),
            conversation_state="open",
        )
        self.data_lost()

    def __ask_user_to_confirm_duplicate_memory(self, duplicate_response: str):
        self.__pending_duplicate_confirmation = True
        self.__pending_duplicate_notice = duplicate_response
        question = self.__rewrite_in_user_language(
            "A very similar memory already exists. Do you still want me to save this new memory anyway?"
        )
        message = self.__merge_user_messages(duplicate_response, question) if duplicate_response else question
        self.send_message(message, conversation_state="open")
        self.data_lost()

    def __handle_pending_duplicate_memory_confirmation(self, user_reply: str):
        draft = self.__pending_memory_draft or {}
        AgentLogger.debug(f"Handling duplicate memory confirmation with reply: {user_reply}")
        result_obj, response = self.__step_json_template(
            DUPLICATE_CONFIRM_TEMPLATE,
            "duplicate memory confirmation",
            draft_memory=self.__format_memory_draft_for_model(draft),
            duplicate_notice=self.__pending_duplicate_notice,
            message=user_reply,
        )
        if result_obj is None or "decision" not in result_obj:
            self.__data_lost_handler(response)
            return

        decision = str(result_obj.get("decision", "")).strip().lower()
        if decision == "confirm":
            self.__save_memory_record(draft)
            self.send_message(
                self.__resolve_user_message(result_obj, "I've saved that memory anyway."),
                conversation_state="closed",
            )
            self.__clear_pending_memory_draft()
            self.data_completed()
            return

        if decision == "cancel":
            self.send_message(
                self.__resolve_user_message(result_obj, "Okay, I won't save this duplicate memory."),
                conversation_state="closed",
            )
            self.__clear_pending_memory_draft()
            self.data_completed()
            return

        if decision == "revise":
            updated_summary = str(result_obj.get("summary", draft.get("summary", ""))).strip()
            updated_content = str(result_obj.get("content", draft.get("content", ""))).strip()
            updated_tags = self.__normalize_tags(result_obj.get("tags", draft.get("tags", [])))
            draft["summary"] = updated_summary
            draft["content"] = updated_content
            draft["tags"] = updated_tags
            draft["source_text"] = self.__get_state_request()
            self.__pending_memory_draft = self.__normalize_memory_number_fields(draft)
            self.__pending_duplicate_confirmation = False
            self.__pending_duplicate_notice = ""
            self.__ask_user_to_confirm_memory_draft(
                self.__pending_memory_draft,
                self.__resolve_user_message(result_obj, "I've updated the draft memory."),
            )
            return

        self.send_message(
            self.__resolve_user_message(
                result_obj,
                "Should I save this memory anyway even though it looks like a duplicate?",
            ),
            conversation_state="open",
        )
        self.data_lost()

    def __handle_pending_memory_confirmation(self, user_reply: str):
        if self.__pending_duplicate_confirmation:
            self.__handle_pending_duplicate_memory_confirmation(user_reply)
            return

        draft = self.__pending_memory_draft or {}
        AgentLogger.debug(f"Handling pending memory confirmation with reply: {user_reply}")
        result_obj, response = self.__step_json_template(
            SAVE_CONFIRM_TEMPLATE,
            "memory save confirmation",
            draft_memory=self.__format_memory_draft_for_model(draft),
            message=user_reply,
        )
        if result_obj is None or "decision" not in result_obj:
            self.__data_lost_handler(response)
            return

        decision = str(result_obj.get("decision", "")).strip().lower()
        if decision == "confirm":
            is_duplicate, duplicate_response = self.__check_duplicate_memory_with_model(draft)
            if is_duplicate:
                self.__ask_user_to_confirm_duplicate_memory(duplicate_response)
                return

            self.__save_memory_record(draft)
            self.send_message(self.__resolve_user_message(result_obj, "I've saved that memory."), conversation_state="closed")
            self.__clear_pending_memory_draft()
            self.data_completed()
            return

        if decision == "cancel":
            self.send_message(self.__resolve_user_message(result_obj, "Okay, I won't save this memory."), conversation_state="closed")
            self.__clear_pending_memory_draft()
            self.data_completed()
            return

        if decision == "revise":
            updated_summary = str(result_obj.get("summary", draft.get("summary", ""))).strip()
            updated_content = str(result_obj.get("content", draft.get("content", ""))).strip()
            updated_tags = self.__normalize_tags(result_obj.get("tags", draft.get("tags", [])))
            draft["summary"] = updated_summary
            draft["content"] = updated_content
            draft["tags"] = updated_tags
            draft["source_text"] = self.__get_state_request()
            self.__pending_memory_draft = self.__normalize_memory_number_fields(draft)
            self.__ask_user_to_confirm_memory_draft(
                self.__pending_memory_draft,
                self.__resolve_user_message(result_obj, "I've updated the draft memory."),
            )
            return

        self.send_message(
            self.__resolve_user_message(result_obj, "Please confirm whether I should save this memory."),
            conversation_state="open",
        )
        self.data_lost()

    def __handle_Action_Type_Deciding(self):
        data = self.__get_state_request(include_follow_up_context=False)
        AgentLogger.debug(f"Data received for memory action type deciding: {data}")
        result_obj, _ = self.__handle_selection_prompt(
            data=data,
            template_with_message=ACTION_TYPE_TEMPLATES["with_message"],
            template_without_message=ACTION_TYPE_TEMPLATES["without_message"],
            context="memory action type deciding",
            key="action_type",
        )
        if result_obj is None:
            return

        action_type = int(result_obj["action_type"])
        if action_type == 0:
            self.send_message(
                self.__resolve_user_message(
                    result_obj,
                    "Could you clarify what you'd like me to do with memory?",
                ),
                conversation_state="open",
            )
            self.data_lost()
        elif action_type == 1:
            self.save_memory()
        elif action_type == 2:
            self.retrieve_memory()
        elif action_type == 3:
            self.list_memories()
        elif action_type == 4:
            self.delete_memory()
        elif action_type == 5:
            self.update_memory()

    def __handle_Saving(self):
        if self.__pending_memory_draft is not None:
            self.__handle_pending_memory_confirmation(self.__get_latest_user_reply())
            return

        data = self.__get_state_request()

        response = self.__prompt_with_optional_message(
            SAVE_MEMORY_TEMPLATES["with_message"] if data else SAVE_MEMORY_TEMPLATES["without_message"],
            data,
        )
        result_obj = self.__load_json_from_response(response, "memory saving")
        if result_obj is None:
            self.__data_lost_handler(response)
            return
        status = str(result_obj.get("status", "")).strip().lower()
        summary = str(result_obj.get("summary", "")).strip()
        content = str(result_obj.get("content", "")).strip()
        if status != "ready" or not summary or not content:
            self.send_message(
                self.__resolve_user_message(result_obj, "What exactly would you like me to remember?"),
                conversation_state="open",
            )
            self.data_lost()
            return

        self.__pending_memory_draft = {
            "summary": summary,
            "content": content,
            "tags": self.__normalize_tags(result_obj.get("tags", [])),
            "source_text": data or content,
        }
        self.__pending_memory_draft = self.__normalize_memory_number_fields(self.__pending_memory_draft)
        self.__ask_user_to_confirm_memory_draft(
            self.__pending_memory_draft,
            self.__resolve_user_message(result_obj, "I've prepared a memory draft for you."),
        )

    def __handle_Retrieving(self):
        data = self.__get_state_request()
        user_request = (data or "").strip()
        if not user_request:
            self.send_message(
                self.__rewrite_in_user_language("What would you like me to look up from memory?"),
                conversation_state="open",
            )
            self.data_lost()
            return

        search_query, keywords, follow_up = self.__extract_retrieval_query(user_request)
        query_terms = self.__build_search_terms(search_query or user_request, keywords)
        if not query_terms:
            self.send_message(
                follow_up or self.__rewrite_in_user_language("What part of the memory would you like me to look up?"),
                conversation_state="open",
            )
            self.data_lost()
            return

        candidates = self.__find_candidate_memories(query_terms, top_k=5)
        if not candidates:
            self.send_message(self.__rewrite_in_user_language("I couldn't find a matching memory."), conversation_state="closed")
            self.data_completed()
            return

        self.__touch_memories(candidates)
        result_obj, _ = self.__step_json_template(
            RETRIEVE_RESPONSE_TEMPLATE,
            "memory retrieval response",
            query=search_query or user_request,
            matched_memories=self.__format_candidate_memories(candidates),
        )
        if result_obj is None:
            top_match = candidates[0]
            self.send_message(top_match.get("content", top_match.get("summary", "")), conversation_state="closed")
        else:
            self.send_message(result_obj.get("response_to_user", ""), conversation_state="closed")
        self.data_completed()

    def __handle_Listing(self):
        listed_memories = list(self.__json_obj.get("items", []))
        if listed_memories:
            self.__set_last_listed_memories(listed_memories)
        else:
            self.__clear_last_listed_memories()
        result_obj, _ = self.__step_json_template(
            LIST_MEMORIES_TEMPLATE,
            "memory list",
            current_time=self.__now_string(),
            memories=json.dumps(self.__json_obj, ensure_ascii=False),
        )
        if result_obj is None:
            self.send_message(self.__rewrite_in_user_language("I couldn't list memories right now."), conversation_state="closed")
        else:
            self.send_message(self.__resolve_user_message(result_obj, "I couldn't list memories right now."), conversation_state="closed")
        self.data_completed()

    def __handle_Deleting(self):
        data = self.__get_state_request()
        query = (data or "").strip()
        if not query:
            self.send_message(self.__rewrite_in_user_language("Which memory would you like me to delete?"), conversation_state="open")
            self.data_lost()
            return

        search_candidates = self.__find_candidate_memories(self.__build_search_terms(query, []), top_k=8)
        candidates = self.__merge_candidate_memories(search_candidates, self.__last_listed_memories, limit=8)
        if not candidates:
            self.send_message(self.__rewrite_in_user_language("I couldn't find a matching memory to delete."), conversation_state="closed")
            self.data_completed()
            return

        result_obj, response = self.__step_json_template(
            DELETE_MEMORY_TEMPLATE,
            "memory delete",
            message=query,
            candidate_memories=self.__format_candidate_memories(candidates),
        )
        if result_obj is None:
            self.__data_lost_handler(response)
            return
        if "items" not in result_obj:
            self.send_message(self.__resolve_user_message(result_obj, "Which memory should I delete?"), conversation_state="open")
            self.data_lost()
            return

        target_ids = set(result_obj.get("items", []))
        if not target_ids:
            self.send_message(self.__resolve_user_message(result_obj, "Which memory should I delete?"), conversation_state="open")
            self.data_lost()
            return

        before = len(self.__json_obj["items"])
        self.__json_obj["items"] = [item for item in self.__json_obj["items"] if item.get("id") not in target_ids]
        deleted_count = before - len(self.__json_obj["items"])
        if deleted_count > 0:
            self.__remove_from_last_listed_memories(target_ids)
            self.__save_memories_to_file()
            self.send_message(self.__resolve_user_message(result_obj, "I've deleted the selected memory."), conversation_state="closed")
        else:
            self.send_message(self.__rewrite_in_user_language("I couldn't find the exact memory to delete."), conversation_state="closed")
        self.data_completed()

    def __handle_Updating(self):
        data = self.__get_state_request()
        query = (data or "").strip()
        if not query:
            self.send_message(
                self.__rewrite_in_user_language("Which memory should I update, and what should I change it to?"),
                conversation_state="open",
            )
            self.data_lost()
            return

        search_candidates = self.__find_candidate_memories(self.__build_search_terms(query, []), top_k=8)
        candidates = self.__merge_candidate_memories(search_candidates, self.__last_listed_memories, limit=8)
        if not candidates:
            self.send_message(self.__rewrite_in_user_language("I couldn't find a matching memory to update."), conversation_state="closed")
            self.data_completed()
            return

        result_obj, response = self.__step_json_template(
            UPDATE_MEMORY_TEMPLATE,
            "memory update",
            message=query,
            candidate_memories=self.__format_candidate_memories(candidates),
        )
        if result_obj is None:
            self.__data_lost_handler(response)
            return
        if "id" not in result_obj:
            self.send_message(self.__resolve_user_message(result_obj, "Which memory should I update?"), conversation_state="open")
            self.data_lost()
            return

        target_id = result_obj["id"]
        for memory in self.__json_obj.get("items", []):
            if memory.get("id") == target_id:
                memory["summary"] = result_obj.get("summary", memory.get("summary", ""))
                memory["content"] = result_obj.get("content", memory.get("content", ""))
                memory["tags"] = self.__normalize_tags(result_obj.get("tags", memory.get("tags", [])))
                memory["updated_at"] = self.__now_string()
                memory["last_accessed_at"] = memory["updated_at"]
                self.__update_last_listed_memory(memory)
                self.__save_memories_to_file()
                self.send_message(self.__resolve_user_message(result_obj, "I've updated that memory."), conversation_state="closed")
                self.data_completed()
                return

        self.send_message(self.__rewrite_in_user_language("I couldn't find the exact memory to update."), conversation_state="closed")
        self.data_completed()

    def __cleanup_chat_history(self):
        self.__chat_agent.clear_memory()
        AgentLogger.debug("Memory agent chat history cleared.")

    def on_enter_Idle(self):
        AgentLogger.debug("Entering MemoryAgent Idle state.")
        self.__active_request = ""
        self.__clear_pending_memory_draft()
        self.__cleanup_chat_history()

    def on_enter_Action_Type_Deciding(self):
        AgentLogger.debug("Entering MemoryAgent Action_Type_Deciding state.")
        self.__exe_inference(self.__handle_Action_Type_Deciding)

    def on_enter_Action_Type_Waiting(self):
        AgentLogger.debug("Entering MemoryAgent Action_Type_Waiting state. Waiting for user input.")

    def on_enter_Saving(self):
        AgentLogger.debug("Entering MemoryAgent Saving state.")
        self.__exe_inference(self.__handle_Saving)

    def on_enter_Saving_Waiting(self):
        AgentLogger.debug("Entering MemoryAgent Saving_Waiting state. Waiting for user input.")

    def on_enter_Retrieving(self):
        AgentLogger.debug("Entering MemoryAgent Retrieving state.")
        self.__exe_inference(self.__handle_Retrieving)

    def on_enter_Retrieving_Waiting(self):
        AgentLogger.debug("Entering MemoryAgent Retrieving_Waiting state. Waiting for user input.")

    def on_enter_Listing(self):
        AgentLogger.debug("Entering MemoryAgent Listing state.")
        self.__exe_inference(self.__handle_Listing)

    def on_enter_Deleting(self):
        AgentLogger.debug("Entering MemoryAgent Deleting state.")
        self.__exe_inference(self.__handle_Deleting)

    def on_enter_Deleting_Waiting(self):
        AgentLogger.debug("Entering MemoryAgent Deleting_Waiting state. Waiting for user input.")

    def on_enter_Updating(self):
        AgentLogger.debug("Entering MemoryAgent Updating state.")
        self.__exe_inference(self.__handle_Updating)

    def on_enter_Updating_Waiting(self):
        AgentLogger.debug("Entering MemoryAgent Updating_Waiting state. Waiting for user input.")


agent_model = MemoryAgent()
