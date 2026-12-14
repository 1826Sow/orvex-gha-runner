#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "[1/4] Bash syntax"
bash -n entrypoint.sh

echo "[2/4] Target repository and runner labels"
grep -Fq 'value: 1826Sow/Orvex' render.yaml
grep -Fq 'value: self-hosted,linux,x64,orvex-ci' render.yaml

echo "[3/4] PAT is removed from the workflow process environment"
grep -Fq 'env -u GITHUB_PAT runuser -u runner -- env' entrypoint.sh

echo "[4/4] Runner executes one job per registration"
grep -Fq './run.sh --once' entrypoint.sh
grep -Fq -- '--ephemeral' entrypoint.sh

echo "Static validation passed. This does not replace image-build, Render, Podman, or isolation tests."
