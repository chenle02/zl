#!/usr/bin/env bash
# All of zl's checks, run locally (the repo uses no hosted CI).
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m py_compile zl.py
bash -n scripts/check.sh
bin/zl completion zsh | diff -u completions/_zl - || { echo "completions/_zl is stale: bin/zl completion zsh > completions/_zl"; exit 1; }
if command -v xmllint >/dev/null; then xmllint --noout assets/zl.svg; fi
python3 - <<'PY'
import tomllib, pathlib
for f in ["pyproject.toml", "papers.example.toml"]:
    tomllib.loads(pathlib.Path(f).read_text())
PY
uv run --quiet --with pytest pytest -q tests
echo "all checks passed"
