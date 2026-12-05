import os
import tempfile
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

_temp_dir = tempfile.TemporaryDirectory()
os.environ["REMO_DB_PATH"] = os.path.join(_temp_dir.name, "remo-test.sqlite3")
os.environ["APP_ENCRYPTION_KEY"] = Fernet.generate_key().decode("ascii")

from src import remo


class ReviewEvidenceTests(unittest.TestCase):
    def test_patch_line_numbers_only_include_additions(self):
        patch_text = (
            "@@ -8,3 +8,4 @@ def update():\n"
            " unchanged()\n"
            "-    old_value = 1\n"
            "+    api_key = 'ghp_" + "A" * 36 + "'\n"
            "+    return value\n"
        )

        self.assertEqual(
            remo.parse_changed_lines(patch_text),
            {9: '    api_key = "[REDACTED]"', 10: "    return value"},
        )

    def test_findings_require_real_changed_line_evidence(self):
        changed = {"src/app.py": {14: "    return account.name"}}
        issue = {
            "file": "src/app.py",
            "line_start": 14,
            "line_end": 14,
            "evidence": "return account.name",
            "severity": "high",
            "confidence": 0.9,
            "why": "The value can be null here.",
            "fixes": ["Guard the account before reading its name."],
        }

        findings, rejected = remo.validate_findings({"issues": [issue]}, changed)

        self.assertEqual(findings, [issue])
        self.assertEqual(rejected, 0)

    def test_unverifiable_file_or_quote_is_excluded(self):
        issue = {
            "file": "src/other.py",
            "line_start": 99,
            "line_end": 99,
            "evidence": "made up line",
            "severity": "high",
            "confidence": 0.8,
            "why": "Unsupported.",
            "fixes": ["Fix it."],
        }

        findings, rejected = remo.validate_findings(
            {"issues": [issue]}, {"src/app.py": {1: "real changed line"}}
        )

        self.assertEqual(findings, [])
        self.assertEqual(rejected, 1)

    def test_log_and_diff_redaction_covers_common_token_shapes(self):
        bearer = "Bearer token-value-1234567890"
        github_token = "ghp_" + "A" * 36
        jwt = "eyJ" + "a" * 20 + ".eyJ" + "b" * 20 + "." + "c" * 20
        generic_token = "generic-token-value-123456"
        redacted = remo._redact_text(
            f"Authorization: {bearer}; GITHUB_TOKEN={github_token}; "
            f"ACCESS_TOKEN={generic_token}; session={jwt}"
        )

        self.assertNotIn("token-value-1234567890", redacted)
        self.assertNotIn(github_token, redacted)
        self.assertNotIn(generic_token, redacted)
        self.assertNotIn(jwt, redacted)


class GatewayConfigurationTests(unittest.IsolatedAsyncioTestCase):
    async def test_ai_review_defaults_to_free_gateway_model(self):
        class FakeResponse:
            status_code = 200

            @staticmethod
            def json():
                return {"choices": [{"message": {"content": '{"issues": []}'}}]}

        class FakeClient:
            def __init__(self):
                self.request = None

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

            async def post(self, _url, *, json, **_kwargs):
                self.request = json
                return FakeResponse()

        client = FakeClient()
        with patch.dict(os.environ, {"AI_GATEWAY_API_KEY": "test-key"}, clear=True):
            with patch.object(remo.httpx, "AsyncClient", return_value=client):
                findings, rejected = await remo._ai_review("owner/repo", 1, "abc123", {}, [])

        self.assertEqual((findings, rejected), ([], 0))
        self.assertEqual(client.request["model"], "nvidia/nemotron-3.5-lightning-free")

    async def test_ai_review_surfaces_redacted_gateway_error_details(self):
        class FakeResponse:
            status_code = 403

            @staticmethod
            def json():
                return {
                    "error": {
                        "code": "customer_verification_required",
                        "message": "Bearer test-token-value-123456 was rejected.",
                    }
                }

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

            async def post(self, *_args, **_kwargs):
                return FakeResponse()

        from fastapi import HTTPException

        with patch.dict(os.environ, {"AI_GATEWAY_API_KEY": "test-key"}, clear=True):
            with patch.object(remo.httpx, "AsyncClient", return_value=FakeClient()):
                with self.assertRaises(HTTPException) as context:
                    await remo._ai_review("owner/repo", 1, "abc123", {}, [])

        self.assertIn("customer_verification_required", context.exception.detail)
        self.assertNotIn("test-token-value-123456", context.exception.detail)


class ConnectorSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = FastAPI()
        cls.app.include_router(remo.router)
        cls.app.dependency_overrides[remo.require_user] = lambda: "test-user"
        cls.app.dependency_overrides[remo._csrf] = lambda: None
        cls.client = TestClient(cls.app)

    def test_user_cannot_read_another_users_connector(self):
        with remo._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO users(id, login, created_at) VALUES (?, ?, ?)",
                ("owner", "owner", "test"),
            )
        remo._save_connector("owner", "vercel", "a-private-token")

        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as context:
            remo._get_token("another-user", "vercel")

        self.assertEqual(getattr(context.exception, "status_code", None), 409)

    def test_denied_review_does_not_call_github_or_gateway(self):
        with patch.object(remo, "_get_token", side_effect=AssertionError("connector was called")) as get_token:
            response = self.client.post(
                "/api/github/review",
                json={"repository": "owner/repo", "pull_request": 42, "approved": False},
            )

        self.assertEqual(response.status_code, 403)
        get_token.assert_not_called()
        with remo._db() as db:
            row = db.execute(
                "SELECT action, outcome FROM audit_log WHERE user_id=? ORDER BY id DESC LIMIT 1",
                ("test-user",),
            ).fetchone()
        self.assertEqual((row["action"], row["outcome"]), ("review_pull_request", "denied"))

    def test_denied_deployment_inspection_does_not_call_vercel(self):
        with patch.object(remo, "_vercel_get", side_effect=AssertionError("connector was called")) as get_vercel:
            response = self.client.post(
                "/api/vercel/inspect-deployment",
                json={"project_id": "project", "deployment_id": "deployment", "approved": False},
            )

        self.assertEqual(response.status_code, 403)
        get_vercel.assert_not_called()
        with remo._db() as db:
            row = db.execute(
                "SELECT action, outcome FROM audit_log WHERE user_id=? ORDER BY id DESC LIMIT 1",
                ("test-user",),
            ).fetchone()
        self.assertEqual((row["action"], row["outcome"]), ("inspect_vercel_deployment", "denied"))


if __name__ == "__main__":
    unittest.main()
