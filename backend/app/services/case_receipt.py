"""办理回执领域服务：整改办理单位出具的回执，是移动查验包的法定材料之一。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class CaseReceiptService(BaseModuleService):
    MODULE = "case_receipt"
    ENTITY = "办理回执"
    OPERATION_TERM = "签收回执"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "回执编号", "案件编号", "整改单编号", "回执类型", "办理单位",
        "办理人", "签收人", "出具时间", "办理结果",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["回执编号", "案件编号", "办理单位"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"签收回执": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
