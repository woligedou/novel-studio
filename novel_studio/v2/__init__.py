"""六阶成文兼容接口；产品 v0.3 继续使用既有 /api/v2 路由。

本包只新增表、服务和 ``/api/v2`` 路由；v0.1 的 ``/api``、正文、章节版本、
记忆快照和签收账本保持不变。设计边界见 ``docs/V0.2_BUILD_CONTRACT.md``。
"""

from .. import VERSION

__all__ = ["VERSION"]
