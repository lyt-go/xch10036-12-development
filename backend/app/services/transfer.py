"""管养权移交领域服务的兼容别名模块。

正式实现位于 :mod:`app.services.handover`；本模块保留 ``transfer`` 命名，
方便按“移交（transfer）”语义接入的调用方直接导入。
"""
from __future__ import annotations

from app.services.handover import (
    CAPABILITY_ARCHIVE,
    CAPABILITY_PUBLISH,
    CAPABILITY_LABELS,
    HandoverService,
    handover_service,
)

# 语义别名：TransferService 与 HandoverService 是同一个领域服务。
TransferService = HandoverService
transfer_service = handover_service

__all__ = [
    "HandoverService",
    "TransferService",
    "handover_service",
    "transfer_service",
    "CAPABILITY_PUBLISH",
    "CAPABILITY_ARCHIVE",
    "CAPABILITY_LABELS",
]
