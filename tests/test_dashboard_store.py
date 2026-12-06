import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path

from scripts.dashboard_store import (
    dashboard_summary,
    record_application_activity,
    set_application_block_rules,
    set_application_monitoring_enabled,
    sync_website_rules,
    transition_study_session,
    validate_applications,
    validate_domains,
)


class DashboardStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temporary_directory.name) / "dashboard.sqlite3"

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_initial_sync_seeds_rules_without_inventing_history(self):
        result = sync_website_rules(
            ["example.com", "www.example.org"],
            self.database_path,
            datetime(2026, 11, 21, 12, tzinfo=timezone.utc),
        )

        self.assertEqual(result["active_website_rules"], ["example.com", "www.example.org"])
        self.assertFalse(result["history_recorded"])
        summary = dashboard_summary(self.database_path, today=date(2026, 11, 21), days=2)
        self.assertEqual(summary["active_website_rule_count"], 2)
        self.assertEqual(summary["website_rules_status"], "synced")
        self.assertEqual(
            summary["website_rule_changes_by_day"],
            [
                {"date": "2026-11-20", "blocked": 0, "unblocked": 0},
                {"date": "2026-11-21", "blocked": 0, "unblocked": 0},
            ],
        )

    def test_subsequent_rule_changes_are_aggregated_idempotently(self):
        sync_website_rules(["example.com"], self.database_path)
        now = datetime(2026, 11, 21, 12, tzinfo=timezone.utc)

        result = sync_website_rules(["example.org"], self.database_path, now)
        repeated = sync_website_rules(["example.org"], self.database_path, now)

        self.assertEqual(result["added"], ["example.org"])
        self.assertEqual(result["removed"], ["example.com"])
        self.assertEqual(repeated["added"], [])
        self.assertEqual(repeated["removed"], [])
        summary = dashboard_summary(self.database_path, today=date(2026, 11, 21), days=1)
        self.assertEqual(summary["website_rule_changes_by_day"], [
            {"date": "2026-11-21", "blocked": 1, "unblocked": 1}
        ])

    def test_unavailable_application_metrics_are_explicit_and_session_tracking_exists(self):
        summary = dashboard_summary(self.database_path, today=date(2026, 11, 21))

        self.assertEqual(summary["availability"]["study_time"], "available")
        self.assertEqual(
            summary["availability"]["application_activity"],
            "monitoring_disabled",
        )
        self.assertEqual(
            summary["availability"]["blocked_attempts"],
            "application_only; website_attempts_unavailable",
        )

    def test_rule_sync_rejects_non_domains_and_duplicate_entries(self):
        with self.assertRaisesRegex(ValueError, "domain is invalid"):
            validate_domains(["example.com/private"])
        with self.assertRaisesRegex(ValueError, "duplicates"):
            validate_domains(["example.com", "EXAMPLE.COM"])

    def test_store_never_persists_page_content(self):
        sync_website_rules(["example.com"], self.database_path)

        with closing(sqlite3.connect(self.database_path)) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertEqual(
                tables,
                {
                    "website_block_rules",
                    "website_rule_changes",
                    "dashboard_metadata",
                    "study_sessions",
                    "application_block_rules",
                    "application_activity_daily",
                },
            )
            self.assertNotIn(
                "title",
                {row[1] for row in connection.execute("PRAGMA table_info(website_block_rules)")},
            )

    def test_study_session_pause_resume_and_stop_preserve_elapsed_time(self):
        started = datetime(2026, 11, 21, 12, tzinfo=timezone.utc)
        session = transition_study_session(
            "start", self.database_path, study_minutes=2, break_minutes=1, now=started
        )
        self.assertEqual(session["status"], "active")

        paused = transition_study_session(
            "pause", self.database_path, now=started.replace(second=30)
        )
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["total_study_seconds"], 30)

        resumed = transition_study_session(
            "resume", self.database_path, now=started.replace(minute=1)
        )
        self.assertEqual(resumed["status"], "active")
        stopped = transition_study_session(
            "stop", self.database_path, now=started.replace(minute=1, second=30)
        )
        self.assertEqual(stopped["status"], "stopped")
        self.assertEqual(stopped["total_study_seconds"], 60)

    def test_study_timer_completes_study_then_break_without_overcounting(self):
        started = datetime(2026, 11, 21, 12, tzinfo=timezone.utc)
        transition_study_session(
            "start", self.database_path, study_minutes=1, break_minutes=1, now=started
        )

        study = dashboard_summary(
            self.database_path,
            today=started.date(),
            days=1,
            now=started.replace(minute=1),
        )["current_study_session"]
        self.assertEqual(study["phase"], "break")
        self.assertEqual(study["total_study_seconds"], 60)

        completed = dashboard_summary(
            self.database_path,
            today=started.date(),
            days=1,
            now=started.replace(minute=2),
        )["current_study_session"]
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["total_break_seconds"], 60)

    def test_new_study_session_can_start_after_previous_session_expires(self):
        started = datetime(2026, 11, 21, 12, tzinfo=timezone.utc)
        first = transition_study_session(
            "start", self.database_path, study_minutes=1, break_minutes=0, now=started
        )

        second = transition_study_session(
            "start",
            self.database_path,
            study_minutes=2,
            break_minutes=1,
            now=started.replace(minute=1),
        )

        if first is None or second is None:
            self.fail("Starting a study session must return its state")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(second["status"], "active")
        self.assertEqual(second["study_minutes"], 2)

    def test_application_monitoring_requires_active_session_and_protects_system_apps(self):
        with self.assertRaisesRegex(ValueError, "protected"):
            validate_applications(["explorer.exe"])
        self.assertEqual(validate_applications(["Notepad.exe"]), ["notepad"])
        set_application_block_rules(["notepad.exe"], self.database_path)
        set_application_monitoring_enabled(True, self.database_path)

        with self.assertRaisesRegex(ValueError, "only during an enabled study phase"):
            record_application_activity("notepad.exe", 5, True, self.database_path)

        now = datetime(2026, 11, 21, 12, tzinfo=timezone.utc)
        transition_study_session("start", self.database_path, now=now)
        record_application_activity("Notepad.exe", 5, True, self.database_path, now)
        summary = dashboard_summary(
            self.database_path, today=now.date(), days=1, now=now
        )
        self.assertTrue(summary["application_monitoring_enabled"])
        self.assertEqual(summary["blocked_applications"], ["notepad"])
        self.assertEqual(
            summary["application_activity"],
            [{"executable": "notepad", "foreground_seconds": 5, "blocked_attempts": 1}],
        )


if __name__ == "__main__":
    unittest.main()
