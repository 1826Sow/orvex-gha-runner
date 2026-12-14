#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PYTHON_BIN="${PYTHON_BIN:-python3}"
if [ -x /opt/venv/bin/python ]; then PYTHON_BIN="/opt/venv/bin/python"; fi
echo "[1/4] Bash syntax"
bash -n entrypoint.sh
echo "[2/4] Python syntax"
$PYTHON_BIN -m py_compile controller.py test_controller.py
echo "[3/4] Unit tests"
$PYTHON_BIN -m unittest discover -s . -p 'test_*.py' -v
echo "[4/4] Blueprint and security policy"
$PYTHON_BIN - <<'PY'
import yaml
with open("render.yaml", encoding="utf-8") as stream:
    blueprint = yaml.safe_load(stream)
services = blueprint["services"]
web = next(item for item in services if item["name"] == "orvex-ci-dispatcher")
assert web["plan"] == "0.5c-512mb"
env = {item["key"]: item for item in web["envVars"]}
assert env["REDIS_URL"]["sync"] is False
assert env["ORVEX_RUNNER_PLAN_ID"]["value"] == "plan-srv-010"
assert "GITHUB_PAT" in env and env["GITHUB_PAT"]["sync"] is False
print("Blueprint YAML and required secret/plan declarations passed.")
PY
grep -Fq -- '-u REDIS_URL' entrypoint.sh
grep -Fq 'set(key, "dispatching", nx=True' controller.py
echo "Static and unit validation passed; no cloud integration test was run."
