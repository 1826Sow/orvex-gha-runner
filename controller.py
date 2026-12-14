#!/usr/bin/env python3
"""Minimal authenticated GitHub workflow_job -> Render One-Off Job dispatcher."""
import hashlib
import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

REPO = "1826Sow/Orvex"
PORT = int(os.environ.get("PORT", "10000"))
MAX_BODY = 1024 * 1024
_seen_jobs = {}
_lock = threading.Lock()

def required(name):
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value

def trusted_workflow_run(run_id):
    # The workflow_job payload does not include the full source repository object.
    # Resolve the run through GitHub before admitting any runner.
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
    with urlopen(request, timeout=15) as response:
        run = json.loads(response.read().decode())
    head_repo = run.get("head_repository") or {}
    return run.get("head_branch") == "main" and head_repo.get("full_name") == REPO

def render_create_job():
    api_key = required("RENDER_API_KEY")
    service_id = required("RENDER_BASE_SERVICE_ID")
    payload = {
        "startCommand": "/opt/actions-runner/entrypoint.sh",
        "planId": os.environ.get("ORVEX_RUNNER_PLAN_ID", "plan-srv-010"),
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
    with urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode())

class Handler(BaseHTTPRequestHandler):
    server_version = "ORVEX-CI-Dispatcher/1.0"

    def respond(self, code, message):
        body = json.dumps({"status": message}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            return self.respond(200, "ok")
        return self.respond(404, "not found")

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

            event = self.headers.get("X-GitHub-Event", "")
            payload = json.loads(raw)
            if event != "workflow_job":
                return self.respond(202, "ignored event")
            if payload.get("action") != "queued":
                return self.respond(202, "ignored workflow_job action")

            repository = payload.get("repository") or {}
            job = payload.get("workflow_job") or {}
            if repository.get("full_name") != REPO or repository.get("private") is not True:
                return self.respond(403, "repository not allowed")
            labels = set(job.get("labels") or [])
            if "orvex-ci" not in labels:
                return self.respond(202, "job does not target ORVEX runner")
            if job.get("head_branch") != "main":
                return self.respond(403, "only trusted main branch jobs are allowed")

            job_id = str(job.get("id", ""))
            run_id = str(job.get("run_id", ""))
            if not job_id.isdigit() or not run_id.isdigit():
                return self.respond(400, "missing workflow job or run id")
            if not trusted_workflow_run(run_id):
                return self.respond(403, "workflow run is not from trusted main repository")

            now = time.time()
            with _lock:
                for key, stamp in list(_seen_jobs.items()):
                    if now - stamp > 86400:
                        _seen_jobs.pop(key, None)
                if job_id in _seen_jobs:
                    return self.respond(202, "duplicate job ignored")
                _seen_jobs[job_id] = now

            try:
                result = render_create_job()
            except Exception:
                with _lock:
                    _seen_jobs.pop(job_id, None)
                raise
            print(json.dumps({
                "event": "render_job_created",
                "github_job_id": job_id,
                "render_job_id": result.get("id"),
                "repository": REPO,
            }), flush=True)
            return self.respond(202, "one-off runner requested")
        except HTTPError as exc:
            print(f"Render API HTTP error: {exc.code}", flush=True)
            return self.respond(502, "Render API rejected job creation")
        except (URLError, TimeoutError) as exc:
            print(f"Render API connection error: {type(exc).__name__}", flush=True)
            return self.respond(502, "Render API unavailable")
        except Exception as exc:
            print(f"Webhook processing error: {type(exc).__name__}", flush=True)
            return self.respond(500, "webhook processing failed")

    def log_message(self, fmt, *args):
        print("dispatcher: " + fmt % args, flush=True)

if __name__ == "__main__":
    required("GITHUB_WEBHOOK_SECRET")
    required("RENDER_API_KEY")
    required("RENDER_BASE_SERVICE_ID")
    print(f"ORVEX CI dispatcher listening on 0.0.0.0:{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
