#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
echo "[1/5] Bash syntax"
bash -n entrypoint.sh
echo "[2/5] Python syntax"
python3 -m py_compile controller.py
echo "[3/5] Private ORVEX repository and trusted runner label"
grep -Fq 'REPO = "1826Sow/Orvex"' controller.py
grep -Fq '"orvex-ci" not in labels' controller.py
echo "[4/5] HMAC verification and branch restriction"
grep -Fq 'hmac.compare_digest' controller.py
grep -Fq 'head_branch") != "main"' controller.py
grep -Fq 'def trusted_workflow_run(run_id):' controller.py
grep -Fq 'head_repo.get("full_name") == REPO' controller.py
echo "[5/5] Privileged credentials scrubbed from workflow environment"
grep -Fq 'env -u GITHUB_PAT -u RENDER_API_KEY -u GITHUB_WEBHOOK_SECRET' entrypoint.sh
grep -Fq -- '--ephemeral' entrypoint.sh
grep -Fq './run.sh --once' entrypoint.sh
grep -Fq 'type: web' render.yaml
echo "Static validation passed; no Render/GitHub integration test was run."
