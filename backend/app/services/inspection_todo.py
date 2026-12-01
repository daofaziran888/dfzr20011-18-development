"""查验待办领域服务：移动查验包换班复核与迟到证据补验的两条待办线。

- 「换班复核」：整改督办消费移动查验包办理换班时生成/完结；
- 「补验」：下载期间迟到补交的整改后照片走另一条待办补验，
  核验完成后把照片置为已核，但永不改写已出具查验包的冻结清单。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class InspectionTodoService(BaseModuleService):
    MODULE = "inspection_todo"
    ENTITY = "查验待办"
    OPERATION_TERM = "完成补验"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "待办编号", "待办类型", "案件编号", "整改单编号", "查验包编号",
        "关联材料", "责任人", "创建时间", "处理时间", "原因说明",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["待办编号", "待办类型", "案件编号"]
    STATUS_ORDER = ["待处理", "处理中", "已完成", "已撤回"]
    ACTION_RULES = {
        "完成补验": "已完成",
        "受理待办": "处理中",
        "关闭待办": "已撤回",
        "提交确认": "处理中",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["关闭待办", "撤回记录"]

    @staticmethod
    def _now_text() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        # 先提交待办自身状态（基类事务结束），再在独立事务里回写关联照片，
        # 避免在同一进程里嵌套两个 BEGIN IMMEDIATE 连接争抢 SQLite 写锁。
        entry, message = super().run_action(entry_id, action)
        if entry is None:
            return entry, message
        if action == "完成补验":
            photo_id = entry.get("关联照片id")
            if photo_id:
                with store.edit("photo"):
                    photo = store.find("photo", int(photo_id))
                    if photo is not None:
                        photo["status"] = "已确认"
                        photo["pending"] = False
                        photo["核验状态"] = "已核"
                        photo["同步状态"] = "已同步"
            message = "补验完成，迟到照片已核验入卷；原移动查验包清单保持出具时快照不变"
        return entry, message

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry, message = super()._run_action(entry_id, action)
        if entry is None:
            return entry, message
        if action == "完成补验":
            entry["pending"] = False
            entry["处理时间"] = self._now_text()
            if not entry.get("补验结论"):
                entry["补验结论"] = "迟到证据已补验通过"
        return entry, message

    def list_todos(
        self, *, status: str | None = None, todo_type: str | None = None
    ) -> list[dict[str, Any]]:
        rows = list(store.rows(self.MODULE))
        if status:
            rows = [r for r in rows if r.get("status") == status]
        if todo_type:
            rows = [r for r in rows if r.get("待办类型") == todo_type]
        return sorted(rows, key=lambda r: int(r.get("id", 0)), reverse=True)
