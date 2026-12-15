"""Fill an empty database with the made-up demo backlog (total_recall.demo), for screenshots and tests.

    python tools/seed_demo_board.py /tmp/demo.db
    total-recall explore --db /tmp/demo.db          # or simply: total-recall demo
"""
from __future__ import annotations

import sys

from total_recall.demo import seed

if __name__ == "__main__":
    seed(sys.argv[1] if len(sys.argv) > 1 else "demo.db")
