from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# Keep BLAS thread stacks bounded for this small local inference service.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

import joblib
import numpy as np

from scripts.dashboard_store import (
    dashboard_summary,
    default_database_path,
    record_application_activity,
    set_application_block_rules,
    set_application_monitoring_enabled,
    sync_website_rules,
    transition_study_session,
)
from scripts.text_processing import normalize_text


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT))
DEFAULT_MODEL_PATH = BUNDLE_ROOT / "models" / "website_classifier.joblib"
HOST = "127.0.0.1"
PORT = 8765
MAX_REQUEST_BYTES = 300_000
MAX_TITLE_LENGTH = 1_000
MAX_DESCRIPTION_LENGTH = 3_000
EXTENSION_ID_PATTERN = re.compile(r"^[a-p]{32}$")


def _default_token_path(
    *,
    frozen: bool | None = None,
    local_app_data: str | None = None,
) -> Path:
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        return PROJECT_ROOT / "data" / "local" / "bridge_token.txt"
    local_app_data = local_app_data or os.environ.get("LOCALAPPDATA")
    base_path = (
        Path(local_app_data)
        if local_app_data
        else Path.home() / "AppData" / "Local"
    )
    return base_path / "LearningFocus" / "bridge_token.txt"


TOKEN_PATH = _default_token_path()


def validate_extension_id(extension_id: str) -> str:
    if not EXTENSION_ID_PATTERN.fullmatch(extension_id):
        raise ValueError("Extension ID must be exactly 32 lowercase letters from a to p")
    return extension_id


def validate_model_bundle(bundle: Any) -> dict[str, Any]:
    required = {"vectorizer", "classifier", "labels", "thresholds"}
    if not isinstance(bundle, dict) or not required.issubset(bundle):
        raise ValueError("Model file does not contain the expected classifier bundle")
    labels = bundle["labels"]
    thresholds = np.asarray(bundle["thresholds"], dtype=float)
    if (
        not isinstance(labels, list)
        or not labels
        or any(not isinstance(label, str) or not label for label in labels)
        or len(set(labels)) != len(labels)
        or thresholds.shape != (len(labels),)
        or not np.isfinite(thresholds).all()
        or np.any((thresholds < 0) | (thresholds > 1))
    ):
        raise ValueError("Model labels or thresholds are invalid")
    if not callable(getattr(bundle["vectorizer"], "transform", None)) or not callable(
        getattr(bundle["classifier"], "predict_proba", None)
    ):
        raise ValueError("Model bundle is missing required inference methods")
    return {**bundle, "thresholds": thresholds}


def parse_metadata(payload: Any) -> str:
    if not isinstance(payload, dict) or set(payload) != {"title", "description"}:
        raise ValueError("Request must contain only title and description fields")
    title = payload["title"]
    description = payload["description"]
    if not isinstance(title, str) or not isinstance(description, str):
        raise ValueError("Title and description must be strings")
    if len(title) > MAX_TITLE_LENGTH or len(description) > MAX_DESCRIPTION_LENGTH:
        raise ValueError("Title or description exceeds the allowed length")
    text, _, _, _ = normalize_text(title, description)
    if not text:
        raise ValueError("Page title and description are empty")
    return text


def classify_text(model: dict[str, Any], text: str) -> dict[str, Any]:
    features = model["vectorizer"].transform([text])
    probabilities = np.asarray(model["classifier"].predict_proba(features), dtype=float)
    labels = model["labels"]
    thresholds = model["thresholds"]
    if (
        probabilities.shape != (1, len(labels))
        or not np.isfinite(probabilities).all()
        or np.any((probabilities < 0) | (probabilities > 1))
    ):
        raise ValueError("Classifier returned an invalid score matrix")

    scores = probabilities[0]
    matches = [
        {
            "label": labels[index],
            "score": float(scores[index]),
            "threshold": float(thresholds[index]),
        }
        for index in range(len(labels))
        if scores[index] >= thresholds[index]
    ]
    matches.sort(key=lambda result: result["score"], reverse=True)
    return {"advisory_only": True, "suggestions": matches[:3]}


def classify_metadata(model: dict[str, Any], payload: Any) -> dict[str, Any]:
    return classify_text(model, parse_metadata(payload))


def load_bridge_token(path: Path = TOKEN_PATH) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if len(token) < 40:
            raise ValueError(f"Existing bridge token is invalid: {path}")
        return token

    token = secrets.token_urlsafe(32)
    path.write_text(token + "\n", encoding="utf-8")
    return token


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(
        self,
        model: dict[str, Any],
        extension_origin: str,
        token: str,
        dashboard_database: Path | None = None,
        port: int | None = None,
    ) -> None:
        self.model = model
        self.extension_origin = extension_origin
        self.bridge_token = token
        self.dashboard_database = dashboard_database or default_database_path()
        super().__init__((HOST, PORT if port is None else port), BridgeRequestHandler)


class BridgeRequestHandler(BaseHTTPRequestHandler):
    server: BridgeServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        if not self._has_expected_host():
            self._send_json(403, {"error": "Request host is not allowed"})
            return
        if self.path == "/v1/health":
            self._send_json(200, {"status": "ok", "model_loaded": True})
            return
        if self.path == "/v1/extension/token":
            if self.headers.get("Origin") != self.server.extension_origin:
                self._send_json(403, {"error": "Request origin is not allowed"})
                return
            self._send_json(200, {"token": self.server.bridge_token})
            return
        if self.path != "/v1/dashboard/summary":
            self._send_json(404, {"error": "Not found"})
            return
        origin = self.headers.get("Origin")
        if origin is not None and origin != self.server.extension_origin:
            self._send_json(403, {"error": "Request origin is not allowed"})
            return
        supplied_token = self.headers.get("X-Learning-Focus-Token", "")
        if not hmac.compare_digest(supplied_token, self.server.bridge_token):
            self._send_json(401, {"error": "Bridge token is missing or invalid"})
            return
        try:
            summary = dashboard_summary(self.server.dashboard_database)
        except sqlite3.Error:
            self._send_json(500, {"error": "Dashboard storage is unavailable"})
            return
        self._send_json(200, summary)

    def do_OPTIONS(self) -> None:
        if not self._has_expected_host() or self.headers.get("Origin") != self.server.extension_origin:
            self.send_error(403)
            return
        requested_headers = {
            value.strip().lower()
            for value in self.headers.get("Access-Control-Request-Headers", "").split(",")
            if value.strip()
        }
        allowed_method = (
            "GET"
            if self.path in {"/v1/dashboard/summary", "/v1/extension/token"}
            else "POST"
        )
        if (
            self.path not in {
                "/v1/classify",
                "/v1/dashboard/rules",
                "/v1/dashboard/summary",
                "/v1/extension/token",
            }
            or self.headers.get("Access-Control-Request-Method") != allowed_method
            or not requested_headers.issubset({"content-type", "x-learning-focus-token"})
        ):
            self.send_error(403)
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self.server.extension_origin)
        self.send_header("Access-Control-Allow-Methods", f"{allowed_method}, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Learning-Focus-Token")
        self.send_header("Access-Control-Max-Age", "300")
        self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        extension_paths = {"/v1/classify", "/v1/dashboard/rules"}
        dashboard_paths = {
            "/v1/dashboard/application-activity",
            "/v1/dashboard/application-monitoring",
            "/v1/dashboard/application-rules",
            "/v1/dashboard/session",
        }
        if self.path not in extension_paths | dashboard_paths:
            self._send_json(404, {"error": "Not found"})
            return
        origin = self.headers.get("Origin")
        if (
            not self._has_expected_host()
            or (self.path in extension_paths and origin != self.server.extension_origin)
            or (self.path in dashboard_paths and origin is not None)
        ):
            self._send_json(403, {"error": "Request origin is not allowed"})
            return
        supplied_token = self.headers.get("X-Learning-Focus-Token", "")
        if not hmac.compare_digest(supplied_token, self.server.bridge_token):
            self._send_json(401, {"error": "Bridge token is missing or invalid"})
            return
        if self.headers.get_content_type() != "application/json":
            self._send_json(415, {"error": "Content-Type must be application/json"})
            return

        content_length = self.headers.get("Content-Length")
        try:
            body_length = int(content_length) if content_length is not None else -1
        except ValueError:
            body_length = -1
        if body_length < 0:
            self._send_json(400, {"error": "A valid Content-Length header is required"})
            return
        if body_length > MAX_REQUEST_BYTES:
            self._send_json(413, {"error": "Request body is too large"})
            return

        try:
            payload = json.loads(self.rfile.read(body_length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            self._send_json(400, {"error": str(error)})
            return

        if self.path == "/v1/dashboard/session":
            if (
                not isinstance(payload, dict)
                or set(payload) - {"action", "study_minutes", "break_minutes"}
                or "action" not in payload
            ):
                self._send_json(400, {"error": "Request must contain an action and optional session durations"})
                return
            try:
                session = transition_study_session(
                    payload["action"],
                    self.server.dashboard_database,
                    payload.get("study_minutes", 25),
                    payload.get("break_minutes", 5),
                )
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
                return
            except sqlite3.Error:
                self._send_json(500, {"error": "Dashboard storage is unavailable"})
                return
            self._send_json(200, {"current_study_session": session})
            return

        if self.path == "/v1/dashboard/application-rules":
            if not isinstance(payload, dict) or set(payload) != {"blocked_applications"}:
                self._send_json(400, {"error": "Request must contain only blocked_applications"})
                return
            try:
                applications = set_application_block_rules(
                    payload["blocked_applications"], self.server.dashboard_database
                )
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
                return
            except sqlite3.Error:
                self._send_json(500, {"error": "Dashboard storage is unavailable"})
                return
            self._send_json(200, {"blocked_applications": applications})
            return

        if self.path == "/v1/dashboard/application-monitoring":
            if not isinstance(payload, dict) or set(payload) != {"enabled"}:
                self._send_json(400, {"error": "Request must contain only enabled"})
                return
            try:
                enabled = set_application_monitoring_enabled(
                    payload["enabled"], self.server.dashboard_database
                )
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
                return
            except sqlite3.Error:
                self._send_json(500, {"error": "Dashboard storage is unavailable"})
                return
            self._send_json(200, {"application_monitoring_enabled": enabled})
            return

        if self.path == "/v1/dashboard/application-activity":
            expected_fields = {"executable", "foreground_seconds", "blocked_attempt"}
            if not isinstance(payload, dict) or set(payload) != expected_fields:
                self._send_json(400, {"error": "Application activity fields are invalid"})
                return
            try:
                record_application_activity(
                    payload["executable"],
                    payload["foreground_seconds"],
                    payload["blocked_attempt"],
                    self.server.dashboard_database,
                )
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
                return
            except sqlite3.Error:
                self._send_json(500, {"error": "Dashboard storage is unavailable"})
                return
            self._send_json(200, {"recorded": True})
            return

        if self.path == "/v1/dashboard/rules":
            if not isinstance(payload, dict) or set(payload) != {"domains"}:
                self._send_json(400, {"error": "Request must contain only a domains field"})
                return
            try:
                result = sync_website_rules(payload["domains"], self.server.dashboard_database)
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
                return
            except sqlite3.Error:
                self._send_json(500, {"error": "Dashboard storage is unavailable"})
                return
            self._send_json(
                200,
                {
                    "active_website_rule_count": len(result["active_website_rules"]),
                    "history_recorded": result["history_recorded"],
                },
            )
            return

        try:
            text = parse_metadata(payload)
        except ValueError as error:
            self._send_json(400, {"error": str(error)})
            return
        try:
            result = classify_text(self.server.model, text)
        except ValueError:
            self._send_json(500, {"error": "Local model inference failed validation"})
            return
        self._send_json(200, result)

    def _has_expected_host(self) -> bool:
        return self.headers.get("Host") == f"{HOST}:{self.server.server_address[1]}"

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.close_connection = True
        self.send_response(status)
        if self.headers.get("Origin") == self.server.extension_origin:
            self.send_header("Access-Control-Allow-Origin", self.server.extension_origin)
            self.send_header("Vary", "Origin")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local website classifier bridge")
    parser.add_argument("--extension-id", required=True, help="Chrome extension ID from chrome://extensions")
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL_PATH)
    parser.add_argument("--port", type=int, default=PORT, help="Loopback port (0 selects an available port)")
    args = parser.parse_args()

    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    extension_id = validate_extension_id(args.extension_id)
    if not args.model.is_file():
        raise FileNotFoundError(f"Trained model not found: {args.model}")
    model = validate_model_bundle(joblib.load(args.model))
    token = load_bridge_token()
    server = BridgeServer(
        model,
        f"chrome-extension://{extension_id}",
        token,
        port=args.port,
    )

    print(f"Local classifier listening at http://{HOST}:{server.server_address[1]}", flush=True)
    print(f"Allowed extension origin: {server.extension_origin}", flush=True)
    print(f"Local authentication material is stored at: {TOKEN_PATH}", flush=True)
    print(
        "The configured extension retrieves it from the local service. Page metadata is processed locally "
        "and is not logged or stored. Press Ctrl+C to stop.",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping local classifier.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
