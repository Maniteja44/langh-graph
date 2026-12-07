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

    def test_review_output_variations_are_normalized(self):
        issue = {"file": "a.py", "evidence": "x"}
        cases = {
            "bare list": ([], {"issues": []}),
            "findings key": ({"findings": [issue]}, {"issues": [issue]}),
            "null issues": ({"issues": None}, {"issues": []}),
            "single issue": (issue, {"issues": [issue]}),
            "empty object": ({"issues": {}}, {"issues": []}),
            "empty string": ({"issues": ""}, {"issues": []}),
            "none text": ({"issues": "No issues found."}, {"issues": []}),
            "json string": ({"issues": '[{"file": "a.py", "evidence": "x"}]'}, {"issues": [issue]}),
            "nested": ({"issues": {"issues": [issue]}}, {"issues": [issue]}),
            "dict of issues": ({"issues": {"1": issue, "2": issue}}, {"issues": [issue, issue]}),
            "issue object": ({"issues": issue}, {"issues": [issue]}),
        }
        for name, (payload, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(remo._normalize_review_payload(payload), expected)

    def test_review_content_parsing_handles_fences_and_prose(self):
        self.assertEqual(remo._parse_review_content('{"issues": []}'), {"issues": []})
        self.assertEqual(remo._parse_review_content('```json\n{"issues": []}\n```'), {"issues": []})
        self.assertEqual(
            remo._parse_review_content('Here is the review: {"issues": []} Thanks!'), {"issues": []}
        )
        self.assertEqual(remo._parse_review_content({"issues": []}), {"issues": []})
        self.assertIsNone(remo._parse_review_content("no json here"))

    def test_truly_unexpected_review_shape_is_still_rejected(self):
        from fastapi import HTTPException

        with self.assertRaises(HTTPException):
            remo.validate_findings(remo._normalize_review_payload({"summary": "looks fine"}), {})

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
    async def test_ai_review_defaults_to_free_cloudflare_model(self):
        class FakeResponse:
            status_code = 200

            @staticmethod
            def json():
                return {"choices": [{"message": {"content": '{"issues": []}'}}]}

        class FakeClient:
            def __init__(self):
                self.url = None
                self.request = None

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

            async def post(self, url, *, json, **_kwargs):
                self.url = url
                self.request = json
                return FakeResponse()

        client = FakeClient()
        with patch.dict(
            os.environ,
            {"AI_GATEWAY_API_KEY": "test-key", "CLOUDFLARE_ACCOUNT_ID": "test-account"},
            clear=True,
        ):
            with patch.object(remo.httpx, "AsyncClient", return_value=client):
                findings, rejected = await remo._ai_review("owner/repo", 1, "abc123", {}, [])

        self.assertEqual((findings, rejected), ([], 0))
        self.assertEqual(
            client.url,
            "https://api.cloudflare.com/client/v4/accounts/test-account/ai/v1/chat/completions",
        )
        self.assertEqual(client.request["model"], "@cf/meta/llama-3.3-70b-instruct-fp8-fast")

    async def _run_review_with_replies(self, replies):
        class FakeResponse:
            status_code = 200

            def __init__(self, content):
                self._content = content

            def json(self):
                return {"choices": [{"message": {"content": self._content}}]}

        class FakeClient:
            def __init__(self):
                self.requests = []

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

            async def post(self, url, *, json, **_kwargs):
                self.requests.append(json)
                return FakeResponse(replies[min(len(self.requests), len(replies)) - 1])

        client = FakeClient()
        changed = {"sample.py": {2: "    return total / count"}}
        with patch.dict(
            os.environ,
            {"AI_GATEWAY_API_KEY": "test-key", "CLOUDFLARE_ACCOUNT_ID": "test-account"},
            clear=True,
        ):
            with patch.object(remo.httpx, "AsyncClient", return_value=client):
                try:
                    result = await remo._ai_review("o/r", 1, "abc", changed, [])
                    error = None
                except remo.HTTPException as exc:
                    result, error = None, exc
        return client, result, error

    async def test_mangled_json_mode_reply_is_retried_without_json_mode(self):
        good = (
            '{"issues": [{"file": "sample.py", "line_start": 2, "line_end": 2, '
            '"evidence": "return total / count", "severity": "high", "confidence": 0.9, '
            '"why": "Divides by zero.", "fixes": ["Guard count == 0."]}]}'
        )
        client, result, error = await self._run_review_with_replies(['{"issues": ":[{"}', good])

        self.assertIsNone(error)
        self.assertEqual(len(result[0]), 1)
        self.assertEqual(len(client.requests), 2)
        self.assertTrue(all("response_format" not in request for request in client.requests))

    async def test_two_unusable_replies_fail_with_a_clear_error(self):
        client, result, error = await self._run_review_with_replies(['{"issues": ":[{"}'])

        self.assertIsNone(result)
        self.assertEqual(error.status_code, 502)
        self.assertIn("unexpected review format", error.detail)
        self.assertEqual(len(client.requests), 2)

    def test_gateway_is_not_ready_without_cloudflare_account_id(self):
        with patch.dict(os.environ, {"AI_GATEWAY_API_KEY": "test-key"}, clear=True):
            self.assertFalse(remo._gateway_ready())

    async def test_ai_review_surfaces_redacted_gateway_error_details(self):
        class FakeResponse:
            status_code = 403

            @staticmethod
            def json():
                return {
                    "success": False,
                    "errors": [
                        {
                            "code": 10000,
                            "message": "Bearer test-token-value-123456 was rejected.",
                        }
                    ],
                }

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

            async def post(self, *_args, **_kwargs):
                return FakeResponse()

        from fastapi import HTTPException

        with patch.dict(
            os.environ,
            {"AI_GATEWAY_API_KEY": "test-key", "CLOUDFLARE_ACCOUNT_ID": "test-account"},
            clear=True,
        ):
            with patch.object(remo.httpx, "AsyncClient", return_value=FakeClient()):
                with self.assertRaises(HTTPException) as context:
                    await remo._ai_review("owner/repo", 1, "abc123", {}, [])

        self.assertIn("10000", context.exception.detail)
        self.assertNotIn("test-token-value-123456", context.exception.detail)


class DatabaseBackendTests(unittest.TestCase):
    def test_unreachable_postgres_falls_back_to_sqlite_instead_of_crashing(self):
        with patch.dict(os.environ, {"REMO_DATABASE_URL": "postgresql://bad"}, clear=False):
            with patch.object(
                remo.psycopg, "connect", side_effect=remo.psycopg.OperationalError("auth failed")
            ):
                try:
                    remo._init_db()
                    self.assertIsNone(remo._database_url())
                finally:
                    remo._postgres_unavailable = False

    def test_postgres_initialization_uses_postgres_column_types(self):
        class FakeConnection:
            def __init__(self):
                self.statements = []

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return None

            def execute(self, statement):
                self.statements.append(statement)

        connection = FakeConnection()
        with patch.dict(os.environ, {"REMO_DATABASE_URL": "postgresql://example"}, clear=False):
            with patch.object(remo.psycopg, "connect", return_value=connection) as connect:
                remo._init_db()

        connect.assert_called_once_with("postgresql://example", connect_timeout=10)
        self.assertTrue(any("encrypted_token BYTEA" in statement for statement in connection.statements))
        self.assertTrue(
            any("GENERATED BY DEFAULT AS IDENTITY" in statement for statement in connection.statements)
        )

    def test_postgres_connection_translates_placeholders_and_commits(self):
        class FakeConnection:
            def __init__(self):
                self.executed = None
                self.committed = False
                self.closed = False

            def execute(self, statement, parameters):
                self.executed = (statement, parameters)

            def commit(self):
                self.committed = True

            def rollback(self):
                raise AssertionError("Unexpected rollback")

            def close(self):
                self.closed = True

        connection = FakeConnection()
        with patch.dict(os.environ, {"REMO_DATABASE_URL": "postgresql://example"}, clear=False):
            with patch.object(remo.psycopg, "connect", return_value=connection) as connect:
                with remo._db() as db:
                    remo._execute(db, "SELECT id FROM users WHERE id=?", ("user-1",))

        connect.assert_called_once_with(
            "postgresql://example",
            connect_timeout=10,
            row_factory=remo.dict_row,
        )
        self.assertEqual(connection.executed, ("SELECT id FROM users WHERE id=%s", ("user-1",)))
        self.assertTrue(connection.committed)
        self.assertTrue(connection.closed)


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
