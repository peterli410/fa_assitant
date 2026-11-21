from copy import deepcopy
from datetime import datetime
import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Literal
from uuid import uuid4

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from pydantic import BaseModel, ConfigDict, Field, model_validator

class ReminderSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reminder_content: str = Field(min_length=1)
    reminder_type: Literal["one-shot", "recurring"]
    date_time: str | None = None
    recurring_type: Literal["daily", "weekly", "monthly", "yearly"] | None = None
    time: str | None = None
    day_of_week: str | None = None
    day_of_month: int | None = Field(default=None, ge=1, le=31)
    month: int | None = Field(default=None, ge=1, le=12)
    day: int | None = Field(default=None, ge=1, le=31)

    @model_validator(mode="after")
    def validate_schedule(self):
        if not self.reminder_content.strip():
            raise ValueError("Reminder content must not be blank.")
        if self.reminder_type == "one-shot":
            required = {"date_time"}
        else:
            required = {"recurring_type", "time"}
            required |= {
                "daily": set(), "weekly": {"day_of_week"},
                "monthly": {"day_of_month"}, "yearly": {"month", "day"},
            }.get(self.recurring_type, set())
        schedule_fields = set(type(self).model_fields) - {"reminder_content", "reminder_type"}
        provided = {name for name in schedule_fields if getattr(self, name) is not None}
        if required != provided:
            raise ValueError(f"This schedule requires exactly: {', '.join(sorted(required))}.")
        if self.time is not None:
            parsed = datetime.strptime(self.time, "%H:%M")
            if parsed.strftime("%H:%M") != self.time:
                raise ValueError("time must use HH:MM (24-hour time).")
        if self.recurring_type == "yearly":
            datetime(2000, self.month, self.day)
        return self

    def trigger(self, timezone):
        if self.reminder_type == "one-shot":
            return DateTrigger(run_date=datetime.fromisoformat(self.date_time), timezone=timezone)
        hour, minute = self.time.split(":")
        fields = {"hour": hour, "minute": minute}
        if self.recurring_type == "weekly":
            weekdays = {name.lower(): name[:3].lower() for name in (
                "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"
            )}
            weekday = self.day_of_week.lower()
            if weekday not in weekdays and weekday not in weekdays.values():
                raise ValueError("day_of_week must be a weekday name, e.g. Monday or mon.")
            fields["day_of_week"] = weekdays.get(weekday, weekday)
        elif self.recurring_type == "monthly":
            fields["day"] = self.day_of_month
        elif self.recurring_type == "yearly":
            fields.update(month=self.month, day=self.day)
        return CronTrigger(timezone=timezone, **fields)


class ReminderService:
    def __init__(self, data_dir: Path, timezone: str | None = None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.data_dir / "reminder_mcp_state.json"
        self.scheduler = BackgroundScheduler(timezone=timezone) if timezone else BackgroundScheduler()
        self.timezone = self.scheduler.timezone
        self._lock = RLock()
        if self.state_path.exists():
            self._state = self._read(self.state_path)
        else:
            reminders = self._read(self.data_dir / "reminders.json", {"items": []})
            active = self._read(self.data_dir / "active_reminders.json", {"items": []})
            self._state = {
                "items": reminders["items"],
                "pending": [dict(item, notification_id=str(uuid4())) for item in active["items"]],
                "next_run": {},
            }
        if not isinstance(self._state, dict) or not isinstance(self._state.get("items"), list):
            raise ValueError("Invalid reminder state: expected an items list.")
        if not isinstance(self._state.get("pending"), list) or not isinstance(self._state.get("next_run"), dict):
            raise ValueError("Invalid reminder state: expected pending and next_run collections.")
        state = deepcopy(self._state)
        seen_ids = set()
        now = self.now()
        for item in state["items"]:
            reminder_id = item["id"]
            if reminder_id in seen_ids:
                raise ValueError(f"Duplicate reminder ID: {reminder_id}")
            seen_ids.add(reminder_id)
            spec = ReminderSpec.model_validate({key: value for key, value in item.items() if key != "id"})
            trigger = spec.trigger(self.timezone)
            if reminder_id not in state["next_run"]:
                next_run = trigger.get_next_fire_time(None, now)
                state["next_run"][reminder_id] = next_run.isoformat() if next_run else None
        self._commit(state)

    @staticmethod
    def _read(path: Path, default=None):
        try:
            with path.open(encoding="utf-8") as handle:
                return json.load(handle)
        except FileNotFoundError:
            if default is not None:
                return deepcopy(default)
            raise

    def _commit(self, state: dict):
        temporary_path = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.data_dir, delete=False) as handle:
                temporary_path = Path(handle.name)
                json.dump(state, handle, ensure_ascii=False, indent=4)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, self.state_path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
        self._state = state

    def now(self) -> datetime:
        return datetime.now(self.timezone)

    def start(self):
        logging.getLogger("apscheduler.executors.default").setLevel(logging.WARNING)
        self.scheduler.add_job(self.process_due_reminders, "interval", seconds=1,
                               id="reminder-dispatch", coalesce=True, max_instances=1)
        self.process_due_reminders()
        self.scheduler.start()

    def close(self):
        if self.scheduler.running:
            self.scheduler.shutdown(wait=True)

    def save_reminder(self, spec: ReminderSpec, reminder_id: str | None = None) -> dict:
        trigger = spec.trigger(self.timezone)
        now = self.now()
        next_run = trigger.get_next_fire_time(None, now)
        if next_run is None or next_run <= now:
            raise ValueError("The reminder must have a future occurrence.")
        with self._lock:
            state = deepcopy(self._state)
            if reminder_id is not None and not any(item["id"] == reminder_id for item in state["items"]):
                raise ValueError(f"Unknown reminder ID: {reminder_id}")
            reminder_id = reminder_id or str(uuid4())
            reminder = dict(spec.model_dump(exclude_none=True), id=reminder_id)
            state["items"] = [item for item in state["items"] if item["id"] != reminder_id] + [reminder]
            state["next_run"][reminder_id] = next_run.isoformat()
            self._commit(state)
            return deepcopy(reminder)

    def list_reminders(self) -> list[dict]:
        with self._lock:
            return [dict(deepcopy(item), next_run_at=self._state["next_run"].get(item["id"]))
                    for item in self._state["items"]]

    def delete_reminder(self, reminder_id: str) -> dict:
        with self._lock:
            state = deepcopy(self._state)
            if not any(item["id"] == reminder_id for item in state["items"] + state["pending"]):
                raise ValueError(f"Unknown reminder ID: {reminder_id}")
            state["items"] = [item for item in state["items"] if item["id"] != reminder_id]
            state["pending"] = [item for item in state["pending"] if item["id"] != reminder_id]
            state["next_run"].pop(reminder_id, None)
            self._commit(state)
            return {"deleted": reminder_id}

    def process_due_reminders(self, now: datetime | None = None):
        now = now or self.now()
        with self._lock:
            state = deepcopy(self._state)
            changed = False
            for reminder in state["items"][:]:
                reminder_id = reminder["id"]
                next_run = state["next_run"].get(reminder_id)
                if next_run is None or datetime.fromisoformat(next_run) > now:
                    continue
                state["pending"].append({
                    "notification_id": str(uuid4()), "id": reminder_id,
                    "reminder_content": reminder["reminder_content"],
                    "scheduled_for": next_run, "date_time": now.isoformat(),
                })
                if reminder["reminder_type"] == "one-shot":
                    state["items"].remove(reminder)
                    del state["next_run"][reminder_id]
                else:
                    spec = ReminderSpec.model_validate({key: value for key, value in reminder.items() if key != "id"})
                    upcoming = spec.trigger(self.timezone).get_next_fire_time(now, now)
                    state["next_run"][reminder_id] = upcoming.isoformat() if upcoming else None
                changed = True
            if changed:
                self._commit(state)

    def get_pending_reminders(self) -> list[dict]:
        self.process_due_reminders()
        with self._lock:
            return deepcopy(self._state["pending"])

    def acknowledge_reminder(self, notification_id: str) -> dict:
        with self._lock:
            state = deepcopy(self._state)
            found = any(item["notification_id"] == notification_id for item in state["pending"])
            state["pending"] = [item for item in state["pending"] if item["notification_id"] != notification_id]
            if found:
                self._commit(state)
            return {"notification_id": notification_id, "acknowledged": found}