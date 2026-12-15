#!/bin/bash
# Run the tests without setting Python up on the host.
#   scripts/test.sh [pytest arguments]          in the Hive image (default: the Hive, smoke and runner suites)
#   scripts/test.sh --host [pytest arguments]   on this machine, in a throwaway virtualenv (needs git; for the runner's tests)
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "${1:-}" = "--host" ]; then
  shift
  [ -d .venv-test ] || { python3 -m venv .venv-test && .venv-test/bin/pip install -q pytest httpx pytest-asyncio; }
  PYTHONPATH=src exec .venv-test/bin/python -m pytest -p no:cacheprovider "${@:-tests/test_backlog_runner.py -q}"
fi
IMAGE="${HIVE_IMAGE:-total-recall:local}"
SUITES="tests"          # the whole folder (it runs to the end since the live-sync test stops its process)
ARGS="${*:-$SUITES -q}"
# Only flags given (for example -rs): run the whole folder with them.
case " $* " in *" tests"*|"  ") ;; *) ARGS="$SUITES $*" ;; esac
docker run --rm -v "$PWD":/w -w /w --entrypoint sh "$IMAGE" -c \
  "python -m pip install -q --target /tmp/pt pytest httpx pytest-asyncio >/dev/null 2>&1; PYTHONPATH=/w/src:/tmp/pt python -m pytest -p no:cacheprovider $ARGS"
