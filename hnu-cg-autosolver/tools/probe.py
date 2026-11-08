#!/usr/bin/env python3
"""独立探针入口（等价于 `python main.py --probe`）。

在项目根目录运行：
    python tools/probe.py
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from main import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(["--probe"]))
