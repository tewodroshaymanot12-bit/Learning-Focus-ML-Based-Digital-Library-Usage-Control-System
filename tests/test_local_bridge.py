import unittest
import json
import threading
import urllib.error
import urllib.request
import tempfile
from unittest.mock import patch
from pathlib import Path

import numpy as np

from scripts.local_bridge import (
    BridgeServer,
    _default_token_path,
    classify_metadata,
    parse_metadata,
    validate_extension_id,
    validate_model_bundle,
)


class FakeVectorizer:
    def transform(self, texts):
        self.texts = texts
        return texts


class FakeClassifier:
    def predict_proba(self, features):
        return np.array([[0.8, 0.6, 0.3, 0.1]])


class InvalidClassifier:
    def predict_proba(self, features):
        return np.array([[1.2, 0.6, 0.3, 0.1]])


class LocalBridgeTests(unittest.TestCase):
    def setUp(self):
        self.model = {
            "vectorizer": FakeVectorizer(),
            "classifier": FakeClassifier(),
            "labels": ["Education", "News", "Chat", "Shop"],
            "thresholds": np.array([0.5, 0.7, 0.2, 0.2]),
        }

    def test_metadata_is_normalized_and_restricted_to_expected_fields(self):
        text = parse_metadata({"title": "Learning", "description": "Study materials"})

        self.assertEqual(text, "Learning Study materials")
        with self.assertRaisesRegex(ValueError, "only title and description"):
            parse_metadata({"title": "Learning", "description": "", "url": "https://example.test"})

    def test_classifier_returns_only_thresholded_top_three_as_advice(self):
        result = classify_metadata(
            self.model,
            {"title": "Learning", "description": "Study materials"},
        )

        self.assertTrue(result["advisory_only"])
        self.assertEqual([item["label"] for item in result["suggestions"]], ["Education", "Chat"])
        self.assertEqual(self.model["vectorizer"].texts, ["Learning Study materials"])

    def test_model_bundle_rejects_mismatched_thresholds(self):
        invalid = {**self.model, "thresholds": np.array([0.5])}

        with self.assertRaisesRegex(ValueError, "labels or thresholds"):
            validate_model_bundle(invalid)

    def test_extension_id_must_be_a_chrome_id(self):
        self.assertEqual(validate_extension_id("a" * 32), "a" * 32)
        with self.assertRaisesRegex(ValueError, "32 lowercase letters"):
            validate_extension_id("not-an-extension-id")

    def test_frozen_bridge_persists_token_outside_its_temporary_bundle(self):
        token_path = _default_token_path(
            frozen=True,
            local_app_data=r"C:\Users\test\AppData\Local",
        )

        self.assertEqual(
            token_path,
            Path(r"C:\Users\test\AppData\Local\LearningFocus\bridge_token.txt"),
        )

    def test_http_endpoint_requires_the_configured_origin_and_token(self):
        extension_origin = f"chrome-extension://{'a' * 32}"
        with patch("scripts.local_bridge.PORT", 0):
            server = BridgeServer(self.model, extension_origin, "t" * 43)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/v1/classify"

            def post(origin, token):
                request = urllib.request.Request(
                    url,
                    data=json.dumps({"title": "Learning", "description": "Study"}).encode(),
                    headers={
                        "Origin": origin,
                        "Content-Type": "application/json",
                        "X-Learning-Focus-Token": token,
                    },
                    method="POST",
                )
                try:
                    return urllib.request.urlopen(request, timeout=3)
                except urllib.error.HTTPError as error:
                    return error

            preflight = urllib.request.Request(
                url,
                headers={
                    "Origin": extension_origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type,x-learning-focus-token",
                },
                method="OPTIONS",
            )
            preflight_response = urllib.request.urlopen(preflight, timeout=3)
            self.assertEqual(preflight_response.code, 204)
            self.assertEqual(
                preflight_response.headers["Access-Control-Allow-Origin"],
                extension_origin,
            )
            denied_origin = post("https://example.test", "t" * 43)
            self.assertEqual(denied_origin.code, 403)
            denied_token = post(extension_origin, "wrong")
            self.assertEqual(denied_token.code, 401)
            accepted = post(extension_origin, "t" * 43)
            self.assertEqual(accepted.code, 200)
            self.assertTrue(json.loads(accepted.read())["advisory_only"])
            self.model["classifier"] = InvalidClassifier()
            invalid_model = post(extension_origin, "t" * 43)
            self.assertEqual(invalid_model.code, 500)
            self.assertEqual(
                json.loads(invalid_model.read())["error"],
                "Local model inference failed validation",
            )
        finally:
            server.shutdown()
            worker.join(timeout=3)
            server.server_close()

    def test_dashboard_rule_sync_is_authenticated_and_health_is_available(self):
        extension_origin = f"chrome-extension://{'a' * 32}"
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = Path(temporary_directory) / "dashboard.sqlite3"
            with patch("scripts.local_bridge.PORT", 0):
                server = BridgeServer(
                    self.model,
                    extension_origin,
                    "t" * 43,
                    dashboard_database=database_path,
                )
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                base_url = f"http://127.0.0.1:{server.server_address[1]}"

                def request(path, origin=None, token=None, payload=None, method=None):
                    headers = {}
                    if origin is not None:
                        headers["Origin"] = origin
                    if token is not None:
                        headers["X-Learning-Focus-Token"] = token
                    body = None
                    if payload is not None:
                        body = json.dumps(payload).encode()
                        headers["Content-Type"] = "application/json"
                    outgoing = urllib.request.Request(
                        base_url + path,
                        data=body,
                        headers=headers,
                        method=method or ("POST" if body is not None else "GET"),
                    )
                    try:
                        with urllib.request.urlopen(outgoing, timeout=3) as response:
                            return response.code, json.loads(response.read())
                    except urllib.error.HTTPError as error:
                        with error:
                            return error.code, json.loads(error.read())

                self.assertEqual(
                    request(
                        "/v1/dashboard/rules",
                        "https://untrusted.example",
                        "t" * 43,
                        {"domains": ["example.com"]},
                    )[0],
                    403,
                )
                self.assertEqual(
                    request(
                        "/v1/dashboard/rules",
                        extension_origin,
                        "invalid",
                        {"domains": ["example.com"]},
                    )[0],
                    401,
                )
                token_status, token_response = request(
                    "/v1/extension/token",
                    origin=extension_origin,
                )
                self.assertEqual(token_status, 200)
                self.assertEqual(token_response, {"token": "t" * 43})
                self.assertEqual(
                    request("/v1/extension/token", origin="https://untrusted.example")[0],
                    403,
                )
                self.assertEqual(request("/v1/extension/token")[0], 403)
                preflight = urllib.request.Request(
                    base_url + "/v1/dashboard/rules",
                    headers={
                        "Origin": extension_origin,
                        "Access-Control-Request-Method": "POST",
                        "Access-Control-Request-Headers": "content-type,x-learning-focus-token",
                    },
                    method="OPTIONS",
                )
                with urllib.request.urlopen(preflight, timeout=3) as preflight_response:
                    self.assertEqual(preflight_response.code, 204)
                    self.assertEqual(
                        preflight_response.headers["Access-Control-Allow-Origin"],
                        extension_origin,
                    )

                first_status, first_result = request(
                    "/v1/dashboard/rules",
                    extension_origin,
                    "t" * 43,
                    {"domains": ["Example.com"]},
                )
                self.assertEqual(first_status, 200)
                self.assertEqual(first_result["active_website_rule_count"], 1)
                self.assertFalse(first_result["history_recorded"])
                invalid_status, invalid_result = request(
                    "/v1/dashboard/rules",
                    extension_origin,
                    "t" * 43,
                    {"domains": ["example.com/private"]},
                )
                self.assertEqual(invalid_status, 400)
                self.assertIn("domain is invalid", invalid_result["error"])

                health_status, health = request("/v1/health")
                self.assertEqual(health_status, 200)
                self.assertEqual(health, {"status": "ok", "model_loaded": True})

                self.assertEqual(
                    request(
                        "/v1/dashboard/summary",
                        "https://untrusted.example",
                        "t" * 43,
                    )[0],
                    403,
                )
                self.assertEqual(
                    request(
                        "/v1/dashboard/summary",
                        token="invalid-token",
                    )[0],
                    401,
                )
                summary_status, summary = request(
                    "/v1/dashboard/summary",
                    token="t" * 43,
                )
                self.assertEqual(summary_status, 200)
                self.assertEqual(summary["active_website_rule_count"], 1)
                self.assertEqual(summary["website_rules_status"], "synced")

                self.assertEqual(
                    request(
                        "/v1/dashboard/session",
                        origin="https://untrusted.example",
                        token="t" * 43,
                        payload={"action": "start"},
                    )[0],
                    403,
                )
                session_status, session_result = request(
                    "/v1/dashboard/session",
                    token="t" * 43,
                    payload={"action": "start", "study_minutes": 30, "break_minutes": 10},
                )
                self.assertEqual(session_status, 200)
                self.assertEqual(session_result["current_study_session"]["status"], "active")

                app_rules_status, app_rules = request(
                    "/v1/dashboard/application-rules",
                    token="t" * 43,
                    payload={"blocked_applications": ["Notepad.exe"]},
                )
                self.assertEqual(app_rules_status, 200)
                self.assertEqual(app_rules["blocked_applications"], ["notepad"])
                self.assertEqual(
                    request(
                        "/v1/dashboard/application-rules",
                        token="t" * 43,
                        payload={"blocked_applications": ["explorer.exe"]},
                    )[0],
                    400,
                )
                self.assertEqual(
                    request(
                        "/v1/dashboard/application-monitoring",
                        token="t" * 43,
                        payload={"enabled": True},
                    )[0],
                    200,
                )
                self.assertEqual(
                    request(
                        "/v1/dashboard/application-activity",
                        token="t" * 43,
                        payload={
                            "executable": "notepad.exe",
                            "foreground_seconds": 5,
                            "blocked_attempt": True,
                        },
                    )[0],
                    200,
                )
                updated_summary_status, updated_summary = request(
                    "/v1/dashboard/summary",
                    token="t" * 43,
                )
                self.assertEqual(updated_summary_status, 200)
                self.assertTrue(updated_summary["application_monitoring_enabled"])
                self.assertEqual(updated_summary["application_activity"][0]["blocked_attempts"], 1)
            finally:
                server.shutdown()
                worker.join(timeout=3)
                server.server_close()


if __name__ == "__main__":
    unittest.main()
