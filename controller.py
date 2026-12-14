#!/usr/bin/env python3
"""Authenticated GitHub workflow_job dispatcher for disposable Render runners."""
import hashlib
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import redis

REPO = "1826Sow/Orvex"
PORT = int(os.environ.get("PORT", "10000"))
MAX_BODY = 1024 * 1024
IDEMPOTENCY_TTL_SECONDS = 7 * 24 * 60 * 60
RUNNER_PLAN_ID = os.environ.get("ORVEX_RUNNER_PLAN_ID", "2c-4g")
_store = None

def required(name):
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value

def store():
    global _store
    if _store is None:
        _store = redis.Redis.from_url(
            required("REDIS_URL"),
            decode_responses=True,
            socket_connect_timeout=3,
            socket_timeout=3,
            health_check_interval=30,
        )
    return _store

def trusted_workflow_run(run_id, job_branch="main"):
    """Trust main pushes and same-repository PRs targeting main; reject forks."""
    token = required("GITHUB_PAT")
    request = Request(
        f"https://api.github.com/repos/{REPO}/actions/runs/{run_id}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="GET",
    )
    with urlopen(request, timeout=3) as response:
        run = json.loads(response.read().decode())
    head_repo = run.get("head_repository") or {}
    event = run.get("event")
    if event == "push":
        return (
            run.get("head_branch") == "main"
            and job_branch == "main"
            and head_repo.get("full_name") == REPO
        )
    if event != "pull_request" or head_repo.get("full_name") != REPO:
        return False
    if run.get("head_branch") != job_branch:
        return False
    # The workflow-run API supplies the PR base/head repositories. Fail closed
    # when that association is missing, targets another base, or comes from a fork.
    for pull_request in run.get("pull_requests") or []:
        base = pull_request.get("base") or {}
        head = pull_request.get("head") or {}
        base_repo = base.get("repo") or {}
        pr_head_repo = head.get("repo") or {}
        if (
            base.get("ref") == "main"
            and base_repo.get("full_name") == REPO
            and head.get("ref") == job_branch
            and pr_head_repo.get("full_name") == REPO
        ):
            return True
    return False

def render_create_job():
    api_key = required("RENDER_API_KEY")
    service_id = required("RENDER_BASE_SERVICE_ID")
    payload = {
        "startCommand": "/opt/actions-runner/entrypoint.sh",
        "planId": RUNNER_PLAN_ID,
    }
    request = Request(
        f"https://api.render.com/v1/services/{service_id}/jobs",
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urlopen(request, timeout=8) as response:
        return json.loads(response.read().decode())

class Handler(BaseHTTPRequestHandler):
    server_version = "ORVEX-CI-Dispatcher/1.2"

    def respond(self, code, message):
        body = json.dumps({"status": message}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/healthz":
            return self.respond(404, "not found")
        try:
            store().ping()
        except Exception:
            return self.respond(503, "deduplication store unavailable")
        return self.respond(200, "ok")

    def do_POST(self):
        if self.path != "/github-webhook":
            return self.respond(404, "not found")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_BODY:
                return self.respond(413, "invalid body size")
            raw = self.rfile.read(length)
            secret = required("GITHUB_WEBHOOK_SECRET").encode()
            supplied = self.headers.get("X-Hub-Signature-256", "")
            expected = "sha256=" + hmac.new(secret, raw, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(supplied, expected):
                return self.respond(401, "invalid signature")

            if self.headers.get("X-GitHub-Event", "") != "workflow_job":
                return self.respond(202, "ignored event")
            payload = json.loads(raw)
            if payload.get("action") != "queued":
                return self.respond(202, "ignored workflow_job action")

            repository = payload.get("repository") or {}
            job = payload.get("workflow_job") or {}
            if repository.get("full_name") != REPO or repository.get("private") is not True:
                return self.respond(403, "repository not allowed")
            if "orvex-ci" not in set(job.get("labels") or []):
                return self.respond(202, "job does not target ORVEX runner")
            job_id = str(job.get("id", ""))
            run_id = str(job.get("run_id", ""))
            if not job_id.isdigit() or not run_id.isdigit():
                return self.respond(400, "missing workflow job or run id")
            if not trusted_workflow_run(run_id, job.get("head_branch", "")):
                return self.respond(403, "workflow run is not a trusted main push or same-repository PR")

            # Redis SET NX is atomic across dispatcher instances and survives restarts
            # when the Render Key Value store uses paid journal+snapshot persistence.
            key = f"orvex:ci:workflow-job:{job_id}"
            if not store().set(key, "dispatching", nx=True, ex=IDEMPOTENCY_TTL_SECONDS):
                return self.respond(202, "duplicate job ignored")

            try:
                result = render_create_job()
            except HTTPError as exc:
                # A definite 4xx rejection releases the reservation. GitHub does NOT
                # automatically redeliver failed webhooks; an operator must redeliver.
                # Keep the key for 5xx, where acceptance may be ambiguous.
                if 400 <= exc.code < 500:
                    store().delete(key)
                raise
            except (URLError, TimeoutError):
                # Outcome is ambiguous; retain the idempotency key to avoid duplicates.
                raise

            render_job_id = result.get("id", "unknown")
            store().set(key, f"created:{render_job_id}", ex=IDEMPOTENCY_TTL_SECONDS)
            print(json.dumps({
                "event": "render_job_created",
                "github_job_id": job_id,
                "render_job_id": render_job_id,
                "repository": REPO,
            }), flush=True)
            return self.respond(202, "one-off runner requested")
        except HTTPError as exc:
            print(f"External API HTTP error: {exc.code}", flush=True)
            return self.respond(502, "external API rejected or could not confirm job creation")
        except (URLError, TimeoutError) as exc:
            print(f"External API connection error: {type(exc).__name__}", flush=True)
            return self.respond(502, "external API outcome uncertain; duplicate suppressed")
        except Exception as exc:
            print(f"Webhook processing error: {type(exc).__name__}", flush=True)
            return self.respond(503, "dispatcher dependency or processing failure")

    def log_message(self, fmt, *args):
        print("dispatcher: " + fmt % args, flush=True)

if __name__ == "__main__":
    required("GITHUB_WEBHOOK_SECRET")
    required("GITHUB_PAT")
    required("RENDER_API_KEY")
    required("RENDER_BASE_SERVICE_ID")
    store().ping()
    print(f"ORVEX CI dispatcher listening on 0.0.0.0:{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
