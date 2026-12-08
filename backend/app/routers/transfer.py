"""管养权移交路由的 transfer 命名兼容模块。

``/api/transfer`` 别名路由在 :mod:`app.routers.handover` 中构建，
并已在 ``app.routers.ROUTERS`` 中注册；这里暴露同一 ``router`` 对象。
"""
from __future__ import annotations

from app.routers.handover import alias_router as router
from app.routers.handover import router as handover_router

__all__ = ["router", "handover_router"]
