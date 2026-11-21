from datetime import timedelta
import ast
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import sys
import unittest
from unittest.mock import Mock, patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from reminder_service import ReminderService, ReminderSpec


class ReminderServiceTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.service = ReminderService(self.path, "UTC")
        self.addCleanup(self.service.close)

    def one_shot(self):
        return ReminderSpec(reminder_content="Take medicine", reminder_type="one-shot",
                            date_time=(self.service.now() + timedelta(minutes=5)).isoformat())

    def test_scheduler_execution_info_is_suppressed_but_errors_remain_visible(self):
        logger = logging.getLogger("apscheduler.executors.default")
        original_level = logger.level
        self.addCleanup(logger.setLevel, original_level)
        handler = logging.Handler()
        handler.emit = Mock()
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        root_level = logging.getLogger().level
        with patch.object(self.service.scheduler, "start"):
            self.service.start()
        logger.info('Job "ReminderService.process_due_reminders" executed successfully')
        handler.emit.assert_not_called()
        logger.warning("Job execution delayed")
        logger.error("Job execution failed")
        self.assertEqual([call.args[0].levelno for call in handler.emit.call_args_list],
                         [logging.WARNING, logging.ERROR])
        self.assertEqual(logging.getLogger().level, root_level)

    def test_legacy_agent_suppresses_scheduler_execution_info(self):
        # Importing the legacy module starts its agent; isolate its startup method.
        source = Path(__file__).resolve().parents[1] / "reminder_agent.py"
        tree = ast.parse(source.read_text())
        agent = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                     and node.name == "ReminderAgent")
        start = next(node for node in agent.body if isinstance(node, ast.FunctionDef)
                     and node.name == "start")
        namespace = {"logging": logging}
        isolated = ast.ClassDef(name="ReminderAgent", bases=[], keywords=[],
                                body=[start], decorator_list=[])
        module = ast.fix_missing_locations(ast.Module(body=[isolated], type_ignores=[]))
        exec(compile(module, str(source), "exec"), namespace)
        logger = logging.getLogger("apscheduler.executors.default")
        original_level = logger.level
        self.addCleanup(logger.setLevel, original_level)
        scheduler = Mock()
        instance = namespace["ReminderAgent"]()
        instance._ReminderAgent__scheduler = scheduler
        instance.start()
        scheduler.start.assert_called_once()
        self.assertFalse(logger.isEnabledFor(logging.INFO))
        self.assertTrue(logger.isEnabledFor(logging.WARNING))
        self.assertTrue(logger.isEnabledFor(logging.ERROR))

    def test_one_shot_becomes_durable_pending_until_acknowledged(self):
        reminder = self.service.save_reminder(self.one_shot())
        self.service.process_due_reminders(self.service.now() + timedelta(minutes=6))
        pending = self.service.get_pending_reminders()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["id"], reminder["id"])
        self.assertEqual(self.service.list_reminders(), [])
        restored = ReminderService(self.path, "UTC")
        self.assertEqual(restored.get_pending_reminders(), pending)
        self.assertTrue(restored.acknowledge_reminder(pending[0]["notification_id"])["acknowledged"])
        self.assertEqual(restored.get_pending_reminders(), [])
        self.assertFalse(restored.acknowledge_reminder(pending[0]["notification_id"])["acknowledged"])

    def test_recurring_types_have_future_occurrences(self):
        schedules = [("daily", {}), ("weekly", {"day_of_week": "Monday"}),
                     ("monthly", {"day_of_month": 31}), ("yearly", {"month": 2, "day": 29})]
        for recurring_type, fields in schedules:
            with self.subTest(recurring_type=recurring_type):
                spec = ReminderSpec(reminder_content="Check", reminder_type="recurring",
                                    recurring_type=recurring_type, time="09:00", **fields)
                reminder = self.service.save_reminder(spec)
                self.assertIsNotNone(self.service._state["next_run"][reminder["id"]])

    def test_recurring_occurrence_is_not_duplicated_and_remains_scheduled(self):
        self.service.save_reminder(ReminderSpec(reminder_content="Walk", reminder_type="recurring",
                                               recurring_type="daily", time="09:00"))
        due = self.service.now() + timedelta(days=2)
        self.service.process_due_reminders(due)
        self.service.process_due_reminders(due)
        self.assertEqual(len(self.service.get_pending_reminders()), 1)
        self.assertEqual(len(self.service.list_reminders()), 1)

    def test_update_replaces_schedule_and_delete_removes_pending(self):
        reminder = self.service.save_reminder(self.one_shot())
        changed = self.one_shot().model_copy(update={"reminder_content": "New content"})
        self.service.save_reminder(changed, reminder["id"])
        self.assertEqual(len(self.service.list_reminders()), 1)
        self.service.process_due_reminders(self.service.now() + timedelta(minutes=6))
        self.assertEqual(self.service.get_pending_reminders()[0]["reminder_content"], "New content")
        self.service.delete_reminder(reminder["id"])
        self.assertEqual(self.service.get_pending_reminders(), [])

    def test_invalid_schedules_and_unknown_ids(self):
        for fields in ({"recurring_type": "weekly", "time": "09:00"},
                       {"recurring_type": "daily", "time": "25:00"},
                       {"recurring_type": "yearly", "time": "09:00", "month": 2, "day": 30}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                ReminderSpec(reminder_content="Check", reminder_type="recurring", **fields)
        with self.assertRaises(ValueError):
            self.service.save_reminder(self.one_shot(), "missing")
        with self.assertRaises(ValueError):
            self.service.delete_reminder("missing")
        with self.assertRaises(ValueError):
            self.service.save_reminder(self.one_shot().model_copy(
                update={"date_time": (self.service.now() - timedelta(minutes=1)).isoformat()}))

    def test_failed_write_does_not_mutate_memory_or_disk(self):
        before = self.service.state_path.read_bytes()
        with patch("reminder_service.os.replace", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.service.save_reminder(self.one_shot())
        self.assertEqual(self.service.list_reminders(), [])
        self.assertEqual(self.service.state_path.read_bytes(), before)

    def test_legacy_import_preserves_sources_and_imports_only_once(self):
        self.service.state_path.unlink()
        item = dict(self.one_shot().model_dump(exclude_none=True), id="legacy")
        source = json.dumps({"items": [item]})
        (self.path / "reminders.json").write_text(source, encoding="utf-8")
        restored = ReminderService(self.path, "UTC")
        self.assertEqual(restored.list_reminders()[0]["id"], "legacy")
        restored.delete_reminder("legacy")
        self.assertEqual(ReminderService(self.path, "UTC").list_reminders(), [])
        self.assertEqual((self.path / "reminders.json").read_text(encoding="utf-8"), source)

    def test_corrupt_state_is_not_overwritten(self):
        self.service.state_path.write_text("broken json", encoding="utf-8")
        with self.assertRaises(ValueError):
            ReminderService(self.path, "UTC")
        self.assertEqual(self.service.state_path.read_text(encoding="utf-8"), "broken json")

    def test_background_scheduler_delivers_without_polling(self):
        delivered = Event()
        original_commit = self.service._commit

        def observe_commit(state):
            original_commit(state)
            if state["pending"]:
                delivered.set()

        self.service.save_reminder(ReminderSpec(
            reminder_content="Timer", reminder_type="one-shot",
            date_time=(self.service.now() + timedelta(seconds=1)).isoformat()))
        with patch.object(self.service, "_commit", side_effect=observe_commit):
            self.service.start()
            self.assertTrue(delivered.wait(timeout=5), "Scheduler did not deliver the reminder")
            self.service.close()


class ReminderMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_stdio_discovery_and_tool_calls(self):
        with TemporaryDirectory() as directory:
            parameters = StdioServerParameters(
                command=sys.executable,
                args=[str(Path(__file__).resolve().parents[1] / "reminder_mcp_server.py"),
                      "--data-dir", directory, "--timezone", "UTC"],
            )
            async with stdio_client(parameters) as (reader, writer):
                async with ClientSession(reader, writer, read_timeout_seconds=15) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    self.assertEqual({tool.name for tool in tools.tools}, {
                        "get_reminder_context", "create_reminder", "update_reminder",
                        "list_reminders", "delete_reminder", "get_pending_reminders",
                        "acknowledge_reminder",
                    })
                    context = await session.call_tool("get_reminder_context", {})
                    self.assertFalse(context.is_error)
                    self.assertEqual(context.structured_content["timezone"], "UTC")
                    created = await session.call_tool("create_reminder", {"reminder": {
                        "reminder_content": "Review architecture", "reminder_type": "recurring",
                        "recurring_type": "weekly", "time": "09:00", "day_of_week": "Monday",
                    }})
                    self.assertFalse(created.is_error)
                    reminder_id = created.structured_content["id"]
                    listed = await session.call_tool("list_reminders", {})
                    self.assertEqual(listed.structured_content["items"][0]["id"], reminder_id)
                    updated = await session.call_tool("update_reminder", {
                        "reminder_id": reminder_id, "reminder": {
                            "reminder_content": "Updated", "reminder_type": "recurring",
                            "recurring_type": "daily", "time": "10:00",
                        },
                    })
                    self.assertFalse(updated.is_error)
                    self.assertEqual(updated.structured_content["reminder_content"], "Updated")
                    invalid = await session.call_tool("create_reminder", {"reminder": {
                        "reminder_content": "Invalid", "reminder_type": "recurring",
                        "recurring_type": "weekly", "time": "09:00",
                    }})
                    self.assertTrue(invalid.is_error)
                    pending = await session.call_tool("get_pending_reminders", {})
                    self.assertEqual(pending.structured_content["items"], [])
                    acknowledged = await session.call_tool("acknowledge_reminder", {"notification_id": "missing"})
                    self.assertFalse(acknowledged.structured_content["acknowledged"])
                    deleted = await session.call_tool("delete_reminder", {"reminder_id": reminder_id})
                    self.assertFalse(deleted.is_error)
                    missing = await session.call_tool("delete_reminder", {"reminder_id": reminder_id})
                    self.assertTrue(missing.is_error)


if __name__ == "__main__":
    unittest.main()