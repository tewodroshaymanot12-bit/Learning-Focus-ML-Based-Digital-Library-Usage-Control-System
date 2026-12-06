from __future__ import annotations

import ipaddress
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator


MAX_BLOCKED_DOMAINS = 1000
DOMAIN_LABEL_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
APPLICATION_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,254}$")
PROTECTED_APPLICATIONS = {
    "csrss",
    "dwm",
    "explorer",
    "fontdrvhost",
    "idle",
    "learningfocus.app",
    "lsass",
    "registry",
    "secure system",
    "services",
    "sihost",
    "smss",
    "svchost",
    "system",
    "wininit",
    "winlogon",
}


def default_database_path() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    base_path = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
    return base_path / "LearningFocus" / "dashboard.sqlite3"


def normalize_domain(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Blocked domains must be strings")
    candidate = value.strip().lower()
    if not candidate or len(candidate) > 253:
        raise ValueError("Blocked domain is empty or too long")

    if candidate.startswith("[") and candidate.endswith("]"):
        try:
            return f"[{ipaddress.IPv6Address(candidate[1:-1]).compressed}]"
        except ipaddress.AddressValueError as error:
            raise ValueError("Blocked domain is invalid") from error

    try:
        candidate = candidate.rstrip(".").encode("idna").decode("ascii")
        address = ipaddress.IPv4Address(candidate)
        return str(address)
    except ipaddress.AddressValueError:
        pass
    except UnicodeError as error:
        raise ValueError("Blocked domain is invalid") from error

    if len(candidate) > 253 or any(
        not DOMAIN_LABEL_PATTERN.fullmatch(label) for label in candidate.split(".")
    ):
        raise ValueError("Blocked domain is invalid")
    return candidate


def validate_domains(domains: Any) -> list[str]:
    if not isinstance(domains, list):
        raise ValueError("domains must be a list")
    if len(domains) > MAX_BLOCKED_DOMAINS:
        raise ValueError(f"A maximum of {MAX_BLOCKED_DOMAINS} blocked domains is supported")
    normalized = [normalize_domain(domain) for domain in domains]
    if len(set(normalized)) != len(normalized):
        raise ValueError("domains must not contain duplicates")
    return sorted(normalized)


def normalize_application_name(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Application names must be strings")
    candidate = value.strip().lower()
    if candidate.endswith(".exe"):
        candidate = candidate[:-4]
    if (
        not candidate
        or not APPLICATION_NAME_PATTERN.fullmatch(candidate)
        or candidate in PROTECTED_APPLICATIONS
    ):
        raise ValueError("Application name is invalid or protected")
    return candidate


def validate_applications(applications: Any) -> list[str]:
    if not isinstance(applications, list) or len(applications) > 500:
        raise ValueError("blocked_applications must be a list of at most 500 entries")
    normalized = [normalize_application_name(application) for application in applications]
    if len(set(normalized)) != len(normalized):
        raise ValueError("blocked_applications must not contain duplicates")
    return sorted(normalized)


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS website_block_rules (
            domain TEXT PRIMARY KEY NOT NULL,
            updated_at_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS website_rule_changes (
            id INTEGER PRIMARY KEY,
            domain TEXT NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('blocked', 'unblocked')),
            occurred_at_utc TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_website_rule_changes_time
            ON website_rule_changes(occurred_at_utc);
        CREATE TABLE IF NOT EXISTS dashboard_metadata (
            key TEXT PRIMARY KEY NOT NULL,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS study_sessions (
            id INTEGER PRIMARY KEY,
            status TEXT NOT NULL CHECK (status IN ('active', 'paused', 'completed', 'stopped')),
            phase TEXT NOT NULL CHECK (phase IN ('study', 'break')),
            study_minutes INTEGER NOT NULL,
            break_minutes INTEGER NOT NULL,
            phase_elapsed_seconds INTEGER NOT NULL DEFAULT 0,
            phase_started_at_utc TEXT,
            total_study_seconds INTEGER NOT NULL DEFAULT 0,
            total_break_seconds INTEGER NOT NULL DEFAULT 0,
            started_at_utc TEXT NOT NULL,
            ended_at_utc TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_study_sessions_started
            ON study_sessions(started_at_utc);
        CREATE TABLE IF NOT EXISTS application_block_rules (
            executable TEXT PRIMARY KEY NOT NULL,
            updated_at_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS application_activity_daily (
            event_date TEXT NOT NULL,
            executable TEXT NOT NULL,
            foreground_seconds INTEGER NOT NULL DEFAULT 0,
            blocked_attempts INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (event_date, executable)
        );
        """
    )
    return connection


@contextmanager
def _open_database(path: Path) -> Iterator[sqlite3.Connection]:
    connection = _connect(path)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def set_application_block_rules(
    applications: Any,
    database_path: Path | None = None,
    now: datetime | None = None,
) -> list[str]:
    normalized = validate_applications(applications)
    timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    path = database_path or default_database_path()
    with _open_database(path) as connection:
        connection.execute("DELETE FROM application_block_rules")
        connection.executemany(
            "INSERT INTO application_block_rules(executable, updated_at_utc) VALUES (?, ?)",
            ((application, timestamp) for application in normalized),
        )
    return normalized


def set_application_monitoring_enabled(
    enabled: Any,
    database_path: Path | None = None,
) -> bool:
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    path = database_path or default_database_path()
    with _open_database(path) as connection:
        connection.execute(
            """
            INSERT INTO dashboard_metadata(key, value)
            VALUES ('application_monitoring_enabled', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            ("1" if enabled else "0",),
        )
    return enabled


def _session_elapsed(session: sqlite3.Row, now: datetime) -> int:
    elapsed = session["phase_elapsed_seconds"]
    if session["status"] == "active" and session["phase_started_at_utc"]:
        phase_started = datetime.fromisoformat(session["phase_started_at_utc"])
        elapsed += max(0, int((now - phase_started).total_seconds()))
    return elapsed


def _advance_study_session(
    connection: sqlite3.Connection,
    now: datetime,
) -> sqlite3.Row | None:
    session = connection.execute(
        "SELECT * FROM study_sessions WHERE status IN ('active', 'paused') ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if session is None or session["status"] != "active":
        return session

    elapsed = _session_elapsed(session, now)
    phase_limit = session["study_minutes" if session["phase"] == "study" else "break_minutes"] * 60
    if elapsed < phase_limit:
        connection.execute(
            """
            UPDATE study_sessions
            SET phase_elapsed_seconds = ?, phase_started_at_utc = ?
            WHERE id = ?
            """,
            (elapsed, now.isoformat(), session["id"]),
        )
    elif session["phase"] == "study" and session["break_minutes"] > 0:
        connection.execute(
            """
            UPDATE study_sessions
            SET phase = 'break', phase_elapsed_seconds = 0, phase_started_at_utc = ?,
                total_study_seconds = ?, total_break_seconds = 0
            WHERE id = ?
            """,
            (now.isoformat(), session["study_minutes"] * 60, session["id"]),
        )
    else:
        study_seconds = (
            session["study_minutes"] * 60
            if session["phase"] == "study"
            else session["total_study_seconds"]
        )
        break_seconds = (
            session["break_minutes"] * 60
            if session["phase"] == "break"
            else session["total_break_seconds"]
        )
        connection.execute(
            """
            UPDATE study_sessions
            SET status = 'completed', phase_elapsed_seconds = ?, phase_started_at_utc = NULL,
                total_study_seconds = ?, total_break_seconds = ?, ended_at_utc = ?
            WHERE id = ?
            """,
            (phase_limit, study_seconds, break_seconds, now.isoformat(), session["id"]),
        )
    return connection.execute(
        "SELECT * FROM study_sessions WHERE id = ?", (session["id"],)
    ).fetchone()


def _serialize_session(session: sqlite3.Row | None, now: datetime) -> dict[str, Any] | None:
    if session is None:
        return None
    elapsed = _session_elapsed(session, now)
    return {
        "id": session["id"],
        "status": session["status"],
        "phase": session["phase"],
        "study_minutes": session["study_minutes"],
        "break_minutes": session["break_minutes"],
        "phase_elapsed_seconds": elapsed,
        "total_study_seconds": session["total_study_seconds"] + (
            elapsed
            if session["status"] in {"active", "paused"} and session["phase"] == "study"
            else 0
        ),
        "total_break_seconds": session["total_break_seconds"] + (
            elapsed
            if session["status"] in {"active", "paused"} and session["phase"] == "break"
            else 0
        ),
        "started_at_utc": session["started_at_utc"],
        "ended_at_utc": session["ended_at_utc"],
    }


def transition_study_session(
    action: Any,
    database_path: Path | None = None,
    study_minutes: Any = 25,
    break_minutes: Any = 5,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    if not isinstance(action, str) or action not in {"start", "pause", "resume", "stop"}:
        raise ValueError("action must be start, pause, resume, or stop")
    if action == "start" and (
        type(study_minutes) is not int
        or not 1 <= study_minutes <= 240
        or type(break_minutes) is not int
        or not 0 <= break_minutes <= 60
    ):
        raise ValueError("study_minutes must be 1–240 and break_minutes must be 0–60")
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        raise ValueError("now must include a timezone")
    current_time = current_time.astimezone(timezone.utc)
    timestamp = current_time.isoformat()
    path = database_path or default_database_path()

    with _open_database(path) as connection:
        session = _advance_study_session(connection, current_time)
        if action == "start":
            if session is not None and session["status"] in {"active", "paused"}:
                raise ValueError("A study session is already active or paused")
            cursor = connection.execute(
                """
                INSERT INTO study_sessions(
                    status, phase, study_minutes, break_minutes, phase_started_at_utc, started_at_utc
                ) VALUES ('active', 'study', ?, ?, ?, ?)
                """,
                (study_minutes, break_minutes, timestamp, timestamp),
            )
            session = connection.execute(
                "SELECT * FROM study_sessions WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        elif action == "pause":
            if session is None or session["status"] != "active":
                raise ValueError("Only an active study session can be paused")
            session = connection.execute(
                "SELECT * FROM study_sessions WHERE id = ?", (session["id"],)
            ).fetchone()
            connection.execute(
                "UPDATE study_sessions SET status = 'paused', phase_started_at_utc = NULL WHERE id = ?",
                (session["id"],),
            )
        elif action == "resume":
            if session is None or session["status"] != "paused":
                raise ValueError("Only a paused study session can be resumed")
            connection.execute(
                "UPDATE study_sessions SET status = 'active', phase_started_at_utc = ? WHERE id = ?",
                (timestamp, session["id"]),
            )
        else:
            if session is None:
                raise ValueError("There is no active or paused study session to stop")
            if session["status"] != "completed":
                elapsed = _session_elapsed(session, current_time)
                total_study = session["total_study_seconds"]
                total_break = session["total_break_seconds"]
                if session["phase"] == "study":
                    total_study += elapsed
                else:
                    total_break += elapsed
                connection.execute(
                    """
                    UPDATE study_sessions
                    SET status = 'stopped', ended_at_utc = ?, phase_started_at_utc = NULL,
                        total_study_seconds = ?, total_break_seconds = ?,
                        phase_elapsed_seconds = ?
                    WHERE id = ?
                    """,
                    (timestamp, total_study, total_break, elapsed, session["id"]),
                )
        session = connection.execute(
            "SELECT * FROM study_sessions ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return _serialize_session(session, current_time)


def record_application_activity(
    executable: Any,
    foreground_seconds: Any,
    blocked_attempt: Any,
    database_path: Path | None = None,
    now: datetime | None = None,
) -> None:
    normalized = normalize_application_name(executable)
    if type(foreground_seconds) is not int or not 1 <= foreground_seconds <= 60:
        raise ValueError("foreground_seconds must be an integer between 1 and 60")
    if not isinstance(blocked_attempt, bool):
        raise ValueError("blocked_attempt must be a boolean")
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        raise ValueError("now must include a timezone")
    current_time = current_time.astimezone(timezone.utc)
    path = database_path or default_database_path()
    with _open_database(path) as connection:
        session = _advance_study_session(connection, current_time)
        monitoring = connection.execute(
            "SELECT value FROM dashboard_metadata WHERE key = 'application_monitoring_enabled'"
        ).fetchone()
        if (
            monitoring is None
            or monitoring["value"] != "1"
            or session is None
            or session["status"] != "active"
            or session["phase"] != "study"
        ):
            raise ValueError("Activity is recorded only during an enabled study phase")
        connection.execute(
            """
            INSERT INTO application_activity_daily(
                event_date, executable, foreground_seconds, blocked_attempts
            ) VALUES (?, ?, ?, ?)
            ON CONFLICT(event_date, executable) DO UPDATE SET
                foreground_seconds = foreground_seconds + excluded.foreground_seconds,
                blocked_attempts = blocked_attempts + excluded.blocked_attempts
            """,
            (current_time.date().isoformat(), normalized, foreground_seconds, int(blocked_attempt)),
        )


def sync_website_rules(
    domains: Any,
    database_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    normalized_domains = validate_domains(domains)
    path = database_path or default_database_path()
    timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()

    with _open_database(path) as connection:
        existing = {
            row["domain"]
            for row in connection.execute("SELECT domain FROM website_block_rules")
        }
        initialized = connection.execute(
            "SELECT value FROM dashboard_metadata WHERE key = 'website_rules_initialized'"
        ).fetchone()
        desired = set(normalized_domains)
        added = sorted(desired - existing)
        removed = sorted(existing - desired)

        connection.executemany(
            """
            INSERT INTO website_block_rules(domain, updated_at_utc) VALUES (?, ?)
            ON CONFLICT(domain) DO UPDATE SET updated_at_utc = excluded.updated_at_utc
            """,
            ((domain, timestamp) for domain in added),
        )
        if removed:
            connection.executemany(
                "DELETE FROM website_block_rules WHERE domain = ?",
                ((domain,) for domain in removed),
            )

        record_history = initialized is not None
        if record_history:
            connection.executemany(
                """
                INSERT INTO website_rule_changes(domain, action, occurred_at_utc)
                VALUES (?, 'blocked', ?)
                """,
                ((domain, timestamp) for domain in added),
            )
            connection.executemany(
                """
                INSERT INTO website_rule_changes(domain, action, occurred_at_utc)
                VALUES (?, 'unblocked', ?)
                """,
                ((domain, timestamp) for domain in removed),
            )
        else:
            connection.execute(
                """
                INSERT INTO dashboard_metadata(key, value)
                VALUES ('website_rules_initialized', '1')
                """
            )

    return {
        "active_website_rules": normalized_domains,
        "added": added,
        "removed": removed,
        "history_recorded": record_history,
    }


def dashboard_summary(
    database_path: Path | None = None,
    today: date | None = None,
    days: int = 7,
    now: datetime | None = None,
) -> dict[str, Any]:
    if days < 1 or days > 90:
        raise ValueError("days must be between 1 and 90")
    path = database_path or default_database_path()
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        raise ValueError("now must include a timezone")
    current_time = current_time.astimezone(timezone.utc)
    current_day = today or current_time.date()
    first_day = current_day - timedelta(days=days - 1)

    with _open_database(path) as connection:
        domains = [
            row["domain"]
            for row in connection.execute(
                "SELECT domain FROM website_block_rules ORDER BY domain"
            )
        ]
        rules_initialized = connection.execute(
            "SELECT value FROM dashboard_metadata WHERE key = 'website_rules_initialized'"
        ).fetchone()
        rows = connection.execute(
            """
            SELECT substr(occurred_at_utc, 1, 10) AS event_day, action, COUNT(*) AS count
            FROM website_rule_changes
            WHERE occurred_at_utc >= ?
            GROUP BY event_day, action
            """,
            (datetime.combine(first_day, datetime.min.time(), timezone.utc).isoformat(),),
        ).fetchall()
        active_session = _advance_study_session(connection, current_time)
        if active_session is None:
            active_session = connection.execute(
                "SELECT * FROM study_sessions ORDER BY id DESC LIMIT 1"
            ).fetchone()
        session = _serialize_session(active_session, current_time)
        application_rules = [
            row["executable"]
            for row in connection.execute(
                "SELECT executable FROM application_block_rules ORDER BY executable"
            )
        ]
        monitoring = connection.execute(
            "SELECT value FROM dashboard_metadata WHERE key = 'application_monitoring_enabled'"
        ).fetchone()
        activity_rows = connection.execute(
            """
            SELECT event_date, executable, foreground_seconds, blocked_attempts
            FROM application_activity_daily
            WHERE event_date >= ?
            ORDER BY event_date DESC, foreground_seconds DESC, executable
            """,
            (first_day.isoformat(),),
        ).fetchall()

    changes = {
        (first_day + timedelta(days=offset)).isoformat(): {"blocked": 0, "unblocked": 0}
        for offset in range(days)
    }
    for row in rows:
        day = row["event_day"]
        if day in changes:
            changes[day][row["action"]] = row["count"]

    application_activity_by_day = {
        (first_day + timedelta(days=offset)).isoformat(): {
            "foreground_seconds": 0,
            "blocked_attempts": 0,
        }
        for offset in range(days)
    }
    activity_totals: dict[str, dict[str, int]] = {}
    for row in activity_rows:
        day = row["event_date"]
        if day in application_activity_by_day:
            application_activity_by_day[day]["foreground_seconds"] += row["foreground_seconds"]
            application_activity_by_day[day]["blocked_attempts"] += row["blocked_attempts"]
        totals = activity_totals.setdefault(
            row["executable"], {"foreground_seconds": 0, "blocked_attempts": 0}
        )
        totals["foreground_seconds"] += row["foreground_seconds"]
        totals["blocked_attempts"] += row["blocked_attempts"]

    monitoring_enabled = monitoring is not None and monitoring["value"] == "1"
    return {
        "active_website_rules": domains,
        "active_website_rule_count": len(domains),
        "website_rules_status": "synced" if rules_initialized else "waiting_for_extension_sync",
        "website_rule_changes_by_day": [
            {"date": day, **counts} for day, counts in changes.items()
        ],
        "current_study_session": session,
        "blocked_applications": application_rules,
        "application_monitoring_enabled": monitoring_enabled,
        "application_activity": [
            {"executable": executable, **totals}
            for executable, totals in sorted(
                activity_totals.items(),
                key=lambda item: (-item[1]["foreground_seconds"], item[0]),
            )
        ],
        "application_activity_by_day": [
            {"date": day, **counts}
            for day, counts in application_activity_by_day.items()
        ],
        "reporting_timezone": "UTC",
        "availability": {
            "study_time": "available",
            "application_activity": "available" if monitoring_enabled else "monitoring_disabled",
            "blocked_attempts": "application_only; website_attempts_unavailable",
        },
    }
