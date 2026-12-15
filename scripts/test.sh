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
IMAGE="${HIVE_IMAGE:-dustlabs/total-recall-hive:latest}"
SUITES="tests/test_hive.py tests/test_hive_quality.py tests/test_inbox.py tests/test_image_files.py tests/test_tr_backup.py tests/test_smoke.py tests/test_backlog_runner.py tests/test_explorer_auth.py tests/test_explorer_tasks.py tests/test_board_sharing.py"
ARGS="${*:-$SUITES -q}"
# Only flags given (for example -rs): keep the default suites. Without this pytest collected the whole folder, where an older test
# starts a live-sync process that never ends.
case " $* " in *" tests/"*|"  ") ;; *) ARGS="$SUITES $*" ;; esac
docker run --rm -v "$PWD":/w -w /w --entrypoint sh "$IMAGE" -c \
  "python -m pip install -q --target /tmp/pt pytest httpx pytest-asyncio >/dev/null 2>&1; PYTHONPATH=/w/src:/tmp/pt python -m pytest -p no:cacheprovider $ARGS"
