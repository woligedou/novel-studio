#!/usr/bin/env python
"""novel-studio 后端启动入口（标准库）。

用法::

    python run_backend.py --port 8765
    python run_backend.py --data-dir .\\data --port 8765

启动成功后会在 stdout 打印一行 JSON（url / port / pid / data_dir），
随后进程持续运行；使用 Ctrl+C 或 Stop-Process 结束。
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from novel_studio.server import main  # noqa: E402  (路径设置后才能导入)


if __name__ == "__main__":
    sys.exit(main())
