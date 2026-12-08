"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

管养权移交路由包含 /api/handover 与 /api/transfer 两套路径，
必须先于通用资源路由注册，否则 /api/handover/<两段路径> 会被
/api/{module}/{entry_id} 按整数 id 校验抢先匹配。
"""
from __future__ import annotations

from app.routers import resource, cross_ref, handover

ROUTERS = [handover.router, handover.alias_router, resource, cross_ref]
