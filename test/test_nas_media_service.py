from datetime import datetime, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from nas_media_service import NasMediaIndex


class NasMediaIndexTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.root = self.path / "nas"
        self.root.mkdir()
        self.index = NasMediaIndex(self.root, "http://192.168.1.20/photos/", self.path / "index.db", "UTC")
        self.addCleanup(self.index.close)

    def test_metadata_only_scan_search_and_encoded_nas_url(self):
        folder = self.root / "Family trip"
        folder.mkdir()
        image = folder / "Holiday #1.jpg"
        image.write_bytes(b"not actual image data")
        (folder / "Holiday.mp4").touch()
        (folder / "ignore.txt").touch()
        timestamp = datetime(2026, 10, 20, 23, 59, tzinfo=timezone.utc).timestamp()
        os.utime(image, (timestamp, timestamp))
        with patch("builtins.open", side_effect=AssertionError("Media bytes must not be read")), \
                patch.object(Path, "open", side_effect=AssertionError("Media bytes must not be read")):
            self.assertEqual(self.index.scan()["added"], 2)
            result = self.index.search("HOLIDAY", "image", "2026-10-20", "2026-10-20")
            self.assertEqual(result["total"], 1)
            item = result["items"][0]
            self.assertEqual(item["url"], "http://192.168.1.20/photos/Family%20trip/Holiday%20%231.jpg")
            self.assertEqual(self.index.get(item["id"]), item)
        self.assertEqual(self.index.search(start_date="2026-10-21")["total"], 1)

    def test_searches_nested_chinese_directory_names_case_insensitively(self):
        nested = self.root / "家庭旅行" / "春节2026年"
        nested.mkdir(parents=True)
        (nested / "合影.jpg").touch()
        (nested / "视频.mp4").touch()
        (self.root / "其他活动").mkdir()
        (self.root / "其他活动" / "合影.jpg").touch()
        self.index.scan()

        result = self.index.search(directory_prefix="春节", media_type="image")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["relative_path"], "家庭旅行/春节2026年/合影.jpg")
        self.assertEqual(self.index.search(directory_prefix="家庭")["total"], 2)
        self.assertEqual(self.index.search(directory_prefix="no-match")["total"], 0)
        self.assertEqual(self.index.search(filename="合影")["total"], 2)

    def test_existing_database_is_migrated_to_searchable_directory_names(self):
        folder = self.root / "旧照片" / "家庭聚会"
        folder.mkdir(parents=True)
        image = folder / "合影.jpg"
        image.touch()
        self.index.scan()
        with self.index._db:
            self.index._db.execute("DROP TABLE media_directories")
            self.index._db.execute("DELETE FROM settings WHERE key='directory_index_version'")

        restored = NasMediaIndex(self.root, self.index.base_url, self.path / "index.db")
        try:
            self.assertEqual(restored.search(directory_prefix="家庭")["total"], 1)
        finally:
            restored.close()

    def test_directory_search_index_tracks_renames_and_removed_photos(self):
        old_folder = self.root / "旧活动"
        old_folder.mkdir()
        image = old_folder / "photo.jpg"
        image.touch()
        self.index.scan()
        new_folder = self.root / "新活动"
        old_folder.rename(new_folder)
        result = self.index.scan()
        self.assertEqual(result["added"], 1)
        self.assertEqual(result["removed"], 1)
        self.assertEqual(self.index.search(directory_prefix="旧活动")["total"], 0)
        self.assertEqual(self.index.search(directory_prefix="新活动")["total"], 1)
        (new_folder / image.name).unlink()
        self.index.scan()
        self.assertEqual(self.index.search(directory_prefix="新活动")["total"], 0)

    def test_incremental_scan_and_restart(self):
        image = self.root / "one.png"
        image.touch()
        self.assertEqual(self.index.scan()["added"], 1)
        original = self.index.search()["items"][0]
        self.assertEqual(self.index.scan()["unchanged"], 1)
        image.write_bytes(b"changed")
        self.assertEqual(self.index.scan()["updated"], 1)
        self.assertEqual(self.index.search()["items"][0]["id"], original["id"])
        restored = NasMediaIndex(self.root, self.index.base_url, self.path / "index.db")
        try:
            self.assertEqual(restored.search()["total"], 1)
        finally:
            restored.close()
        image.unlink()
        self.assertEqual(self.index.scan()["removed"], 1)

    def test_failed_scan_preserves_index(self):
        (self.root / "photo.jpg").touch()
        self.index.scan()
        with patch("nas_media_service.os.walk", side_effect=OSError("NAS offline")):
            with self.assertRaises(OSError):
                self.index.scan()
        self.assertEqual(self.index.search()["total"], 1)
        self.root.rename(self.path / "offline")
        with self.assertRaises(ValueError):
            self.index.scan()
        self.assertEqual(self.index.search()["total"], 1)

    def test_scan_failure_rolls_back_partial_updates(self):
        image = self.root / "photo.jpg"
        image.touch()
        self.index.scan()
        image.write_bytes(b"new version")

        def partial_walk(*args, **kwargs):
            yield str(self.root), [], [image.name]
            raise PermissionError("Unreadable subdirectory")

        with patch("nas_media_service.os.walk", side_effect=partial_walk):
            with self.assertRaises(PermissionError):
                self.index.scan()
        self.assertEqual(self.index.search()["items"][0]["size"], 0)

    def test_timezone_dates_and_unknown_creation_time(self):
        image = self.root / "photo.jpg"
        image.touch()
        timestamp = datetime(2026, 10, 20, 16, 0, tzinfo=timezone.utc).timestamp()
        os.utime(image, (timestamp, timestamp))
        index = NasMediaIndex(self.root, self.index.base_url, self.path / "shanghai.db", "Asia/Shanghai")
        try:
            index.scan()
            self.assertEqual(index.search(start_date="2026-10-20", end_date="2026-10-20")["total"], 0)
            self.assertEqual(index.search(start_date="2026-10-21", end_date="2026-10-21")["total"], 1)
            with index._db:
                index._db.execute("UPDATE media SET created_at=NULL")
            self.assertEqual(index.search(date_field="created", start_date="2026-10-01")["total"], 0)
        finally:
            index.close()

    def test_validation_and_root_binding(self):
        with self.assertRaises(ValueError):
            self.index.search(start_date="2026-10-21", end_date="2026-10-20")
        with self.assertRaises(ValueError):
            self.index.search(sort_by="injected")
        with self.assertRaises(ValueError):
            self.index.search(limit=1000)
        with self.assertRaises(ValueError):
            self.index.get("unknown")
        with self.assertRaises(ValueError):
            NasMediaIndex(self.path, self.index.base_url, self.path / "index.db")
        with self.assertRaises(ValueError):
            NasMediaIndex(self.root, "file:///photos", self.path / "other.db")

    def test_background_refresh_does_not_block_readers_and_publishes_atomically(self):
        image = self.root / "photo.jpg"
        image.touch()
        self.index.scan()
        previous = self.index.context()["last_scan"]
        image.write_bytes(b"new version")
        (self.root / "new.jpg").touch()
        paused = Event()
        release = Event()
        read_finished = Event()
        errors = []

        def slow_walk(*args, **kwargs):
            yield str(self.root), [], [image.name, "new.jpg"]
            paused.set()
            if not release.wait(3):
                raise TimeoutError("Test did not release scan")

        def read_index():
            try:
                result = self.index.search()
                self.assertEqual(result["total"], 1)
                self.assertEqual(result["items"][0]["size"], 0)
                context = self.index.context()
                self.assertEqual(context["refresh_status"], "running")
                self.assertEqual(context["last_scan"], previous)
                self.assertTrue(context["index_ready"])
            except Exception as error:
                errors.append(error)
            finally:
                read_finished.set()

        with patch("nas_media_service.os.walk", side_effect=slow_walk) as walk:
            self.assertEqual(self.index.start_refresh()["refresh_status"], "running")
            try:
                self.assertTrue(paused.wait(1))
                worker = self.index._refresh_thread
                self.index.start_refresh()
                self.assertIs(self.index._refresh_thread, worker)
                reader = Thread(target=read_index)
                reader.start()
                try:
                    self.assertTrue(read_finished.wait(1), "Search blocked behind scan")
                finally:
                    release.set()
                    reader.join(timeout=3)
            finally:
                release.set()
                self.index._refresh_thread.join(timeout=3)
            walk.assert_called_once()
        self.assertEqual(errors, [])
        self.assertEqual(self.index.search()["total"], 2)
        context = self.index.context()
        self.assertEqual(context["refresh_status"], "completed")
        self.assertEqual(context["refresh_result"]["updated"], 1)
        self.assertIsNone(context["refresh_error"])

    def test_background_failure_is_visible_preserves_index_and_can_retry(self):
        image = self.root / "photo.jpg"
        image.touch()
        self.index.scan()
        previous = self.index.context()["last_scan"]
        image.write_bytes(b"changed")

        def failed_walk(*args, **kwargs):
            yield str(self.root), [], [image.name]
            raise PermissionError("Unreadable subdirectory")

        with patch("nas_media_service.os.walk", side_effect=failed_walk):
            with self.assertLogs(level="ERROR"):
                self.index.start_refresh()
                self.index._refresh_thread.join(timeout=3)
        context = self.index.context()
        self.assertEqual(context["refresh_status"], "failed")
        self.assertIn("Unreadable subdirectory", context["refresh_error"])
        self.assertEqual(context["last_scan"], previous)
        self.assertEqual(self.index.search()["items"][0]["size"], 0)
        self.index.start_refresh()
        self.index._refresh_thread.join(timeout=3)
        self.assertEqual(self.index.context()["refresh_status"], "completed")
        self.assertIsNone(self.index.context()["refresh_error"])

    def test_first_index_is_explicitly_not_ready_and_empty_scan_becomes_ready(self):
        self.assertFalse(self.index.context()["index_ready"])
        with self.assertRaisesRegex(ValueError, "not ready"):
            self.index.search()
        self.index.start_refresh()
        self.index._refresh_thread.join(timeout=3)
        self.assertTrue(self.index.context()["index_ready"])
        self.assertEqual(self.index.search()["total"], 0)

    def test_shutdown_cancels_scan_and_rolls_back_pending_changes(self):
        (self.root / "photo.jpg").touch()
        self.index.scan()
        (self.root / "new.jpg").touch()
        paused = Event()

        def slow_walk(*args, **kwargs):
            yield str(self.root), [], ["new.jpg"]
            paused.set()
            if not self.index._stop.wait(3):
                raise TimeoutError("Shutdown did not stop scan")

        with patch("nas_media_service.os.walk", side_effect=slow_walk):
            self.index.start_refresh()
            self.assertTrue(paused.wait(1))
            self.index.close()
        self.assertFalse(self.index._refresh_thread.is_alive())
        with self.assertRaisesRegex(RuntimeError, "closed"):
            self.index.start_refresh()
        restored = NasMediaIndex(self.root, self.index.base_url, self.path / "index.db")
        try:
            self.assertEqual(restored.search()["total"], 1)
        finally:
            restored.close()


if __name__ == "__main__":
    unittest.main()