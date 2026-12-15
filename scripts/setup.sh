#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ ! -e .venv && ! -L .venv ]]; then
    python_bin=$(command -v python3.12 || command -v python3)
    "$python_bin" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else "Qbot requires Python 3.12+")'
    # Ubuntu 的精简安装可能只有 venv，当前检查仅依赖标准库。
    if "$python_bin" -c 'import ensurepip' 2>/dev/null; then
        "$python_bin" -m venv .venv
    else
        "$python_bin" -m venv --without-pip .venv
    fi
fi

.venv/bin/python - <<'PY'
import sqlite3
import sys

if sys.prefix == sys.base_prefix or sys.version_info < (3, 12):
    sys.exit("Expected a Python 3.12+ virtual environment in .venv")
with sqlite3.connect(":memory:") as db:
    version = db.execute("SELECT sqlite_version()").fetchone()[0]
print(f"Qbot environment ready | Python {sys.version.split()[0]} | SQLite {version}")
PY
