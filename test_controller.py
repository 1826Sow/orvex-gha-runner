import hashlib
import hmac
import json
import os
import sys
import types
import unittest
from io import BytesIO
from urllib.error import HTTPError
from unittest.mock import patch

class FakeRedis:
    def __init__(self):
        self.data = {}
    def ping(self):
        return True
    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True
    def delete(self, key):
        self.data.pop(key, None)
    def get(self, key):
        return self.data.get(key)

fake_redis_module = types.ModuleType("redis")
fake_redis_module.Redis = types.SimpleNamespace(from_url=lambda *a, **k: FakeRedis())
sys.modules.setdefault("redis", fake_redis_module)
sys.path.insert(0, os.path.dirname(__file__))
import controller

class Response:
    def __init__(self):
        self.status = None
        self.body = b""
        self.headers = {}
    def send_response(self, status):
        self.status = status
    def send_header(self, key, value):
        self.headers[key] = value
    def end_headers(self):
        pass
    def write(self, body):
        self.body = body

class Harness(controller.Handler):
    def __init__(self, payload, event="workflow_job", signature=None):
        self.path = "/github-webhook"
        self.headers = {
            "Content-Length": str(len(payload)),
            "X-GitHub-Event": event,
            "X-Hub-Signature-256": signature or "",
        }
        self.rfile = BytesIO(payload)
        self.response = Response()
        self.wfile = types.SimpleNamespace(write=self.response.write)
    def send_response(self, status):
        self.response.send_response(status)
    def send_header(self, key, value):
        self.response.send_header(key, value)
    def end_headers(self):
        self.response.end_headers()
    def log_message(self, *args):
        pass

class DispatcherTests(unittest.TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        controller._store = self.redis
        self.env = patch.dict(os.environ, {
            "GITHUB_WEBHOOK_SECRET": "test-secret",
            "GITHUB_PAT": "not-a-real-token",
            "RENDER_API_KEY": "not-a-real-key",
            "RENDER_BASE_SERVICE_ID": "srv-test",
            "REDIS_URL": "redis://test",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.payload = {
            "action": "queued",
            "repository": {"full_name": controller.REPO, "private": True},
            "workflow_job": {
                "id": 12345, "run_id": 67890, "head_branch": "main",
                "labels": ["self-hosted", "orvex-ci"],
            },
        }
        self.raw = json.dumps(self.payload).encode()
        self.signature = "sha256=" + hmac.new(
            b"test-secret", self.raw, hashlib.sha256
        ).hexdigest()

    def send(self, raw=None, signature=None, event="workflow_job"):
        handler = Harness(raw if raw is not None else self.raw, event, signature)
        handler.do_POST()
        return handler.response.status, handler.response.body

    @patch.object(controller, "trusted_workflow_run", return_value=True)
    @patch.object(controller, "render_create_job", return_value={"id": "job-test"})
    def test_valid_webhook_creates_one_job(self, create, trusted):
        status, _ = self.send(signature=self.signature)
        self.assertEqual(status, 202)
        create.assert_called_once_with()
        self.assertEqual(self.redis.get("orvex:ci:workflow-job:12345"), "created:job-test")

    @patch.object(controller, "trusted_workflow_run", return_value=True)
    @patch.object(controller, "render_create_job", return_value={"id": "job-test"})
    def test_duplicate_delivery_is_suppressed(self, create, trusted):
        self.send(signature=self.signature)
        status, _ = self.send(signature=self.signature)
        self.assertEqual(status, 202)
        create.assert_called_once()

    @patch.object(controller, "trusted_workflow_run", return_value=True)
    @patch.object(controller, "render_create_job")
    def test_invalid_signature_rejected(self, create, trusted):
        status, _ = self.send(signature="sha256=invalid")
        self.assertEqual(status, 401)
        create.assert_not_called()

    @patch.object(controller, "trusted_workflow_run", return_value=False)
    @patch.object(controller, "render_create_job")
    def test_untrusted_pull_request_branch_rejected(self, create, trusted):
        self.payload["workflow_job"]["head_branch"] = "feature"
        raw = json.dumps(self.payload).encode()
        sig = "sha256=" + hmac.new(b"test-secret", raw, hashlib.sha256).hexdigest()
        status, _ = self.send(raw, sig)
        self.assertEqual(status, 403)
        create.assert_not_called()

    @patch.object(controller, "trusted_workflow_run", return_value=True)
    @patch.object(controller, "render_create_job")
    def test_wrong_repository_rejected(self, create, trusted):
        self.payload["repository"]["full_name"] = "attacker/repo"
        raw = json.dumps(self.payload).encode()
        sig = "sha256=" + hmac.new(b"test-secret", raw, hashlib.sha256).hexdigest()
        status, _ = self.send(raw, sig)
        self.assertEqual(status, 403)
        create.assert_not_called()

    @patch.object(controller, "trusted_workflow_run", return_value=False)
    @patch.object(controller, "render_create_job")
    def test_untrusted_workflow_source_rejected(self, create, trusted):
        status, _ = self.send(signature=self.signature)
        self.assertEqual(status, 403)
        create.assert_not_called()

    @patch.object(controller, "trusted_workflow_run", return_value=True)
    @patch.object(controller, "render_create_job")
    def test_missing_runner_label_ignored(self, create, trusted):
        self.payload["workflow_job"]["labels"] = ["self-hosted"]
        raw = json.dumps(self.payload).encode()
        sig = "sha256=" + hmac.new(b"test-secret", raw, hashlib.sha256).hexdigest()
        status, _ = self.send(raw, sig)
        self.assertEqual(status, 202)
        create.assert_not_called()

    @patch.object(controller, "trusted_workflow_run", return_value=True)
    @patch.object(controller, "render_create_job", side_effect=HTTPError("https://render.invalid", 429, "rate limited", {}, BytesIO()))
    def test_rate_limit_releases_reservation_for_manual_redelivery(self, create, trusted):
        status, _ = self.send(signature=self.signature)
        self.assertEqual(status, 502)
        self.assertIsNone(self.redis.get("orvex:ci:workflow-job:12345"))

    @patch.object(controller, "trusted_workflow_run", return_value=True)
    @patch.object(controller, "render_create_job", side_effect=HTTPError("https://render.invalid", 503, "unavailable", {}, BytesIO()))
    def test_ambiguous_server_error_keeps_reservation(self, create, trusted):
        status, _ = self.send(signature=self.signature)
        self.assertEqual(status, 502)
        self.assertEqual(self.redis.get("orvex:ci:workflow-job:12345"), "dispatching")

    @patch.dict(os.environ, {"GITHUB_PAT": "fine-grained-test-token"})
    @patch("controller.urlopen")
    def test_trusted_run_queries_github_source_repository_and_push_event(self, urlopen_mock):
        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps({
                    "event": "push",
                    "head_branch": "main",
                    "head_repository": {"full_name": controller.REPO},
                }).encode()
        urlopen_mock.return_value = FakeResponse()
        self.assertTrue(controller.trusted_workflow_run("67890"))
        request = urlopen_mock.call_args.args[0]
        self.assertIn("/actions/runs/67890", request.full_url)
        self.assertEqual(request.get_header("Authorization"), "Bearer fine-grained-test-token")

    @patch.dict(os.environ, {"GITHUB_PAT": "fine-grained-test-token"})
    @patch("controller.urlopen")
    def test_trusted_run_rejects_external_head_repository(self, urlopen_mock):
        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps({
                    "event": "push",
                    "head_branch": "main",
                    "head_repository": {"full_name": "attacker/other"},
                }).encode()
        urlopen_mock.return_value = FakeResponse()
        self.assertFalse(controller.trusted_workflow_run("67890"))

    @patch.dict(os.environ, {"GITHUB_PAT": "fine-grained-test-token"})
    @patch("controller.urlopen")
    def test_trusted_run_rejects_pull_request_event_even_on_main(self, urlopen_mock):
        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps({
                    "event": "pull_request",
                    "head_branch": "main",
                    "head_repository": {"full_name": controller.REPO},
                }).encode()
        urlopen_mock.return_value = FakeResponse()
        self.assertFalse(controller.trusted_workflow_run("67890"))


    @patch.dict(os.environ, {"GITHUB_PAT": "fine-grained-test-token"})
    @patch("controller.urlopen")
    def test_trusted_same_repository_pull_request_to_main(self, urlopen_mock):
        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps({
                    "event": "pull_request",
                    "head_branch": "feature",
                    "head_repository": {"full_name": controller.REPO},
                    "pull_requests": [{
                        "base": {"ref": "main", "repo": {"full_name": controller.REPO}},
                        "head": {"ref": "feature", "repo": {"full_name": controller.REPO}},
                    }],
                }).encode()
        urlopen_mock.return_value = FakeResponse()
        self.assertTrue(controller.trusted_workflow_run("67890", "feature"))

    @patch.dict(os.environ, {"GITHUB_PAT": "fine-grained-test-token"})
    @patch("controller.urlopen")
    def test_trusted_run_rejects_fork_pull_request(self, urlopen_mock):
        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps({
                    "event": "pull_request",
                    "head_branch": "feature",
                    "head_repository": {"full_name": "attacker/Orvex"},
                    "pull_requests": [{
                        "base": {"ref": "main", "repo": {"full_name": controller.REPO}},
                        "head": {"ref": "feature", "repo": {"full_name": "attacker/Orvex"}},
                    }],
                }).encode()
        urlopen_mock.return_value = FakeResponse()
        self.assertFalse(controller.trusted_workflow_run("67890", "feature"))

    @patch.dict(os.environ, {"GITHUB_PAT": "fine-grained-test-token"})
    @patch("controller.urlopen")
    def test_trusted_run_rejects_pull_request_to_non_main_base(self, urlopen_mock):
        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps({
                    "event": "pull_request",
                    "head_branch": "feature",
                    "head_repository": {"full_name": controller.REPO},
                    "pull_requests": [{
                        "base": {"ref": "release", "repo": {"full_name": controller.REPO}},
                        "head": {"ref": "feature", "repo": {"full_name": controller.REPO}},
                    }],
                }).encode()
        urlopen_mock.return_value = FakeResponse()
        self.assertFalse(controller.trusted_workflow_run("67890", "feature"))

if __name__ == "__main__":
    unittest.main()
