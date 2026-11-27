"""novel-studio 后端包。

v0.1 复用既有的 ``memory_vault`` 记忆库核心。为了避免在宿主机全局
site-packages 中安装，本包在导入时把仓库内的 ``vendor/`` 目录加入
``sys.path``；``vendor/memory_vault`` 是原始库的逐字节副本（见
``vendor/NOTICE.md``），不在本项目中修改。
"""

from __future__ import annotations

import sys
from pathlib import Path

VERSION = "0.4.0"
# 产品版本与旧接口合同分开；旧 /api/health 保留兼容值。
API_VERSION = "0.1.0"

REPO_ROOT = Path(__file__).resolve().parent.parent
VENDOR_DIR = REPO_ROOT / "vendor"

if VENDOR_DIR.is_dir() and str(VENDOR_DIR) not in sys.path:
    sys.path.insert(0, str(VENDOR_DIR))

__all__ = ["VERSION", "API_VERSION", "REPO_ROOT", "VENDOR_DIR"]
