"""管养权移交与在途发布授权接口。

所有路径以 /api/handover 开头（并提供 /api/transfer 别名）。
路由在 ROUTERS 中先于通用资源路由注册，避免 /api/handover/<动作>
被 /api/{module}/{entry_id} 抢先匹配。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from app.services.handover import (
    CAPABILITIES,
    handover_service,
)

router = APIRouter(prefix="/api/handover", tags=["管养权移交与发布授权"])


# ---------------------------------------------------------------------
# 请求契约
# ---------------------------------------------------------------------
class UnitPayload(BaseModel):
    code: str
    name: str | None = None
    bridges: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=lambda: list(CAPABILITIES))
    contact: str | None = None


class HandoverPayload(BaseModel):
    bridge: str | None = None
    bridges: list[str] | None = None
    from_unit: str
    to_unit: str
    from_unit_name: str | None = None
    to_unit_name: str | None = None
    publish_unit: str | None = None
    archive_unit: str | None = None
    handover_no: str | None = None
    title: str = "管养权移交记录"
    scope_note: str = ""
    remark: str = ""
    status: str | None = None


class PublishPayload(BaseModel):
    report_id: int | None = None
    report_no: str | None = None
    unit: str
    idempotency_key: str | None = None
    application_no: str | None = None
    remark: str = ""
    interrupted: bool = False


class RetryPayload(BaseModel):
    idempotency_key: str | None = None
    application_no: str | None = None


class RemarkPayload(BaseModel):
    remark: str = ""


class ArchivePayload(BaseModel):
    unit: str
    remark: str = ""


class ResolveConflictPayload(BaseModel):
    remark: str = ""


class CompatActionPayload(BaseModel):
    action: str
    remark: str | None = None


def _ok(message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": True, "message": message, **extra}


def _fail(message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "message": message, **extra}


@router.get("")
def handover_root() -> dict[str, Any]:
    """移交子系统发现入口与汇总计数。"""
    return {
        "ok": True,
        "module": "handover",
        "name": "管养权移交与在途发布授权",
        "counts": {
            "units": len(handover_service.list_units()),
            "handovers": len(handover_service.list_handovers()),
            "archive_todos": len(handover_service.list_archive_todos()),
            "publish_requests": len(handover_service.list_applications()),
            "conflicts_open": len(handover_service.list_conflicts(status="未解决")),
        },
        "paths": [
            "/api/handover/units",
            "/api/handover/handovers",
            "/api/handover/verify?unit=&bridge=",
            "/api/handover/archive-todos",
            "/api/handover/reports/{report_id}/authority",
            "/api/handover/publish-requests",
            "/api/handover/conflicts",
        ],
    }


# ---------------------------------------------------------------------
# 管养单位
# ---------------------------------------------------------------------
@router.get("/units")
def list_units() -> dict[str, Any]:
    return {"items": handover_service.list_units(), "total": len(handover_service.list_units())}


@router.post("/units")
def register_unit(payload: UnitPayload) -> dict[str, Any]:
    try:
        unit = handover_service.register_unit(
            payload.code, payload.name, bridges=payload.bridges,
            capabilities=payload.capabilities, contact=payload.contact)
    except ValueError as exc:
        return _fail(str(exc))
    return _ok(f"管养单位「{unit['name']}」已登记", unit=unit)


# ---------------------------------------------------------------------
# 移交记录
# ---------------------------------------------------------------------
@router.get("/handovers")
def list_handovers(
    bridge: str | None = Query(default=None),
    unit: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    items = handover_service.list_handovers(bridge=bridge, unit=unit, status=status)
    return {"items": items, "total": len(items)}


@router.post("/handovers")
def register_handover(payload: HandoverPayload) -> dict[str, Any]:
    handover, message = handover_service.register_handover(
        bridge=payload.bridge, bridges=payload.bridges,
        from_unit=payload.from_unit, to_unit=payload.to_unit,
        from_unit_name=payload.from_unit_name, to_unit_name=payload.to_unit_name,
        publish_unit=payload.publish_unit, archive_unit=payload.archive_unit,
        handover_no=payload.handover_no, title=payload.title,
        scope_note=payload.scope_note, remark=payload.remark,
        status=payload.status or "交接完成")
    if handover is None:
        return _fail(message)
    return _ok(message, handover=handover)


@router.get("/handovers/{handover_id}")
def get_handover(handover_id: int) -> dict[str, Any]:
    handover = handover_service.get_handover(handover_id)
    if handover is None:
        return _fail(f"移交记录 {handover_id} 不存在")
    return {"handover": handover}


@router.post("/handovers/{handover_id}/complete")
def complete_handover(handover_id: int) -> dict[str, Any]:
    handover, message = handover_service.complete_handover(handover_id)
    if handover is None:
        return _fail(message)
    return _ok(message, handover=handover)


# ---------------------------------------------------------------------
# 资格查证：发布资格 / 归档资格分别查证
# ---------------------------------------------------------------------
@router.get("/verify")
def verify_qualifications(
    unit: str = Query(...),
    bridge: str = Query(...),
    capability: str | None = Query(default=None, pattern="^(publish|archive)$"),
) -> dict[str, Any]:
    if capability:
        return {"ok": True, "check": handover_service.check_eligibility(unit, bridge, capability)}
    return {"ok": True, "verification": handover_service.verify_qualifications(unit, bridge)}


@router.get("/authority/bridge/{bridge_name}")
def bridge_authority(bridge_name: str) -> dict[str, Any]:
    return {"authority": handover_service.authority_chain(bridge_name)}


# ---------------------------------------------------------------------
# 归档待办与报告授权视图
# ---------------------------------------------------------------------
@router.get("/archive-todos")
def archive_todos(
    unit: str | None = Query(default=None),
    bridge: str | None = Query(default=None),
) -> dict[str, Any]:
    items = handover_service.list_archive_todos(unit=unit, bridge=bridge)
    return {"items": items, "total": len(items)}


@router.get("/reports/{report_id}/authority")
def report_authority(report_id: int) -> dict[str, Any]:
    view = handover_service.report_authority(report_id)
    if view is None:
        return _fail(f"评估报告 {report_id} 不存在")
    return {"ok": True, "authority_view": view}


@router.get("/reports/{report_id}/publishers")
def report_publishers(report_id: int) -> dict[str, Any]:
    if handover_service.find_report(report_id=report_id) is None:
        return _fail(f"评估报告 {report_id} 不存在")
    items = handover_service.list_publishers(report_id)
    return {"items": items, "total": len(items)}


@router.post("/reports/{report_id}/archive")
def archive_report(report_id: int, payload: ArchivePayload) -> dict[str, Any]:
    result, message = handover_service.archive_report(report_id, payload.unit, remark=payload.remark)
    if result is None:
        return _fail(message)
    return _ok(message, **result)


# ---------------------------------------------------------------------
# 发布申请：受理、断线重试（幂等）、回执与去向查询
# ---------------------------------------------------------------------
@router.get("/publish-requests")
def list_publish_requests(
    report_id: int | None = Query(default=None),
    report_no: str | None = Query(default=None),
    unit: str | None = Query(default=None),
    bridge: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    items = handover_service.list_applications(
        report_id=report_id, report_no=report_no, unit=unit, bridge=bridge, status=status)
    return {"items": items, "total": len(items)}


@router.post("/publish-requests")
def submit_publish(payload: PublishPayload) -> dict[str, Any]:
    app, message = handover_service.submit_publish(
        report_id=payload.report_id, report_no=payload.report_no, unit=payload.unit,
        idempotency_key=payload.idempotency_key, application_no=payload.application_no,
        remark=payload.remark, interrupted=payload.interrupted)
    if app is None:
        return _fail(message)
    return _ok(message, application=app, receipt=app.get("receipt"), replayed=bool(app.get("replayed")))


@router.get("/publish-requests/{application_id}")
def get_publish_request(application_id: int) -> dict[str, Any]:
    app = handover_service.get_application(application_id=application_id)
    if app is None:
        return _fail(f"发布申请 {application_id} 不存在")
    return {"application": app}


@router.post("/publish-requests/{application_id}/retry")
def retry_publish(application_id: int, payload: RetryPayload | None = None) -> dict[str, Any]:
    key = payload.idempotency_key if payload else None
    app, message = handover_service.retry_publish(application_id=application_id,
                                                 idempotency_key=key)
    if app is None:
        return _fail(message)
    return _ok(message, application=app, receipt=app.get("receipt"), replayed=True)


@router.post("/publish-requests/{application_id}/interrupt")
def interrupt_publish(application_id: int) -> dict[str, Any]:
    app, message = handover_service.mark_interrupted(application_id)
    if app is None:
        return _fail(message)
    return _ok(message, application=app)


@router.post("/publish-requests/{application_id}/return")
def return_publish(application_id: int, payload: RemarkPayload | None = None) -> dict[str, Any]:
    remark = payload.remark if payload else ""
    app, message = handover_service.return_application(application_id, remark=remark)
    if app is None:
        return _fail(message)
    return _ok(message, application=app)


# ---------------------------------------------------------------------
# 冲突
# ---------------------------------------------------------------------
@router.get("/conflicts")
def list_conflicts(
    report_id: int | None = Query(default=None),
    bridge: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    items = handover_service.list_conflicts(report_id=report_id, bridge=bridge, status=status)
    return {"items": items, "total": len(items)}


@router.post("/conflicts/{conflict_id}/resolve")
def resolve_conflict(conflict_id: int, payload: ResolveConflictPayload | None = None) -> dict[str, Any]:
    remark = payload.remark if payload else ""
    conflict, message = handover_service.resolve_conflict(conflict_id, remark=remark)
    if conflict is None:
        return _fail(message)
    return _ok(message, conflict=conflict)


# ---------------------------------------------------------------------
# 通用资源风格兼容入口：/api/handover/{id} 与 /api/handover/{id}/actions
# （必须注册在所有静态段路径之后，避免吞掉 /units、/handovers 等）
# ---------------------------------------------------------------------
@router.get("/{handover_id}")
def get_handover_compat(handover_id: int) -> dict[str, Any]:
    handover = handover_service.get_handover(handover_id)
    if handover is None:
        return _fail(f"移交记录 {handover_id} 不存在")
    return _ok("移交记录查询成功", entry=handover, handover=handover)


@router.post("/{handover_id}/actions")
def handover_action_compat(handover_id: int, payload: CompatActionPayload) -> dict[str, Any]:
    if payload.action in ("完成交接", "complete_handover", "complete"):
        handover, message = handover_service.complete_handover(handover_id)
        if handover is None:
            return _fail(message)
        return _ok(message, entry=handover, handover=handover)
    return _fail(f"动作「{payload.action}」不属于管养权移交可执行范围（支持：完成交接）")


# ---------------------------------------------------------------------
# 别名路由：同一套接口在 /api/transfer 下再暴露一份，便于按“移交”语义接入。
# 注意 APIRouter.add_api_route 会强制拼接自身 prefix，因此别名用独立路由。
# ---------------------------------------------------------------------
alias_router = APIRouter(prefix="/api/transfer", tags=["管养权移交(transfer别名)"])
for _route in list(router.routes):
    if isinstance(_route, APIRoute) and _route.path.startswith("/api/handover"):
        _relative = _route.path[len("/api/handover"):]
        alias_router.add_api_route(
            _relative,
            _route.endpoint,
            methods=list(_route.methods or ["GET"]),
            response_model=_route.response_model,
            status_code=_route.status_code,
            summary=_route.summary,
            include_in_schema=False,
        )
