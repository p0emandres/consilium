#!/bin/sh
# Every check the repo carries: the helper contracts (tests/), then the look (docs/ui/RULES.md as data in tools/uilint.py).
# To also check a real plan: DESK_WORKSPACE=<your workspace> python3 server/plan.py --plan <folder> check
cd "$(dirname "$0")/.." || exit 1
python3 -m unittest discover -s tests -q || exit 1
python3 tools/uilint.py || exit 1
