#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [ "${1:-}" = "--prepare-app" ]; then
    export PATH="$PATH:/usr/local/bin:/opt/homebrew/bin:/Library/Frameworks/Python.framework/Versions/3.12/bin"
else
    trap 'printf "\nЗапуск завершился ошибкой. Нажмите Enter для закрытия. "; read -r _ || true' ERR
fi
if [ ! -x .venv/bin/python ]; then
    for interpreter in python3.12 python3.13 python3.11 python3.10; do
        if command -v "$interpreter" >/dev/null; then
            "$interpreter" -m venv .venv
            break
        fi
    done
fi
if [ ! -x .venv/bin/python ]; then
    printf '%s\n' 'Установите Python 3.12 для macOS с python.org и повторите запуск.'
    exit 1
fi
if [ ! -f .venv/installed-requirements ] || ! cmp -s requirements.txt .venv/installed-requirements; then
    .venv/bin/python -m pip install -r requirements.txt
    cp requirements.txt .venv/installed-requirements
fi
if [ "${1:-}" = "--prepare-app" ]; then
    exec .venv/bin/python - <<'PY'
from pathlib import Path
import sys
import sysconfig

framework = Path(sys.base_prefix) / "Python"
if framework.is_file():
    print(framework)
else:
    print(Path(sysconfig.get_config_var("LIBDIR")) / sysconfig.get_config_var("LDLIBRARY"))
PY
fi
if [ "$#" -gt 0 ]; then
    trap - ERR
    exec .venv/bin/python cli.py "$@"
fi
.venv/bin/python app.py
