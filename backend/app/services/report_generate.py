"""报告生成领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.domain import on_report_published
from app.services.handover import handover_service


class ReportGenerateService(BaseModuleService):
    MODULE = "report_generate"
    ENTITY = "评估报告"
    OPERATION_TERM = "提交审核"
    ACTION_HOLD = None
    LIST_FIELDS = ["报告编号", "对应桥梁", "报告类型", "评估等级", "主要结论", "编制人", "编制日期", "备注说明"]
    REQUIRED_FIELDS = ["报告编号", "对应桥梁", "报告类型"]
    STATUS_ORDER = ["编制中", "待审核", "已发布", "已归档"]
    ACTION_RULES = {"提交审核": "待审核", "审核发布": "已发布", "归档报告": "已归档"}
    NEGATIVE_ACTIONS = []

    def _post_action(self, entry, action):
        if action == "审核发布":
            on_report_published(entry)
            # 把本次确认的发布主体写入只增台账：即使后续管养权移交，
            # 历史报告已经确认的发布者仍然保持可查。
            handover_service.record_publisher(
                entry,
                unit=entry.get("_action_actor"),
                publisher_name=entry.get("编制人"),
                source="review_action",
            )
