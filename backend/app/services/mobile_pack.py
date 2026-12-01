"""移动查验包领域服务。

业务背景
--------
手机端需要为「已签收污染案件」导出一份可离线打开的完整证据文件，供现场换班时
接手人查验整改单与已核照片。本服务保证：

1. 入包材料只来自**本案权威关联**的整改单、办理回执和相应证据照片；
   仅号码相同的另案图（即便填写了相同案件编号）一律排除并留痕。
2. 查验包在出具瞬间固化清单（manifest 快照 + 内容哈希），之后迟到补交的
   照片只进入补验待办，**不修改**已交付清单。
3. 交付物为单个 ZIP（内含 manifest.json、可离线打开的 HTML 查验书、
   单据 JSON/HTML、证据 SVG 与校验和），也可导出单份 JSON 清单。
4. 整改督办消费查验包办理换班复核时，对迟到证据给出明确路由：
   尚未同步 → 等待；已到达待核 → 转「补验」待办；全部已核 → 复核通过。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import secrets
import time
import zipfile
from datetime import datetime
from html import escape as html_escape
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

PACKAGE_MODULE = "mobile_pack"
TODO_MODULE = "inspection_todo"
RECEIPT_MODULE = "case_receipt"
PHOTO_MODULE = "photo"
RECTIFY_MODULE = "rectify"
POLLUTION_MODULE = "pollution"

KIND_RECTIFY = "rectify_order"
KIND_RECEIPT = "handling_receipt"
KIND_PHOTO = "evidence_photo"

KIND_LABELS: dict[str, str] = {
    KIND_RECTIFY: "整改单",
    KIND_RECEIPT: "办理回执",
    KIND_PHOTO: "证据照片",
}
KIND_ORDER = {KIND_RECTIFY: 0, KIND_RECEIPT: 1, KIND_PHOTO: 2}

# 证据关联的权威 ref_type（cross_refs 表）
PHOTO_CASE_REFS = {"photo_of_pollution", "case_evidence", "evidence", "late_evidence"}
PHOTO_RECTIFY_REFS = {"rectify_evidence", "photo_of_rectify"}
RECTIFY_CASE_REFS = {"auto_rectify", "case_rectify", "rectify_of_case"}
RECEIPT_CASE_REFS = {"case_receipt", "receipt_of_case"}
RECEIPT_RECTIFY_REFS = {"rectify_receipt", "receipt_of_rectify"}

CASE_NO_FIELDS = ("案件编号", "关联案件编号", "case_no", "CaseNo")


class MobilePackError(Exception):
    """业务可预期错误，router 据此返回 4xx。"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def canonical_json(obj: Any) -> bytes:
    """与前端 canonicalize 对齐的规范化 JSON（排序键、无空白、不转义中文）。"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def row_code(row: dict[str, Any], *fallback_keys: str) -> str:
    for key in (*fallback_keys, "登记编号", "回执编号", "待办编号"):
        value = row.get(key)
        if value not in (None, ""):
            return str(value)
    return f"ID-{row.get('id', '?')}"


def is_verified_photo(row: dict[str, Any]) -> bool:
    verify_state = str(row.get("核验状态", "") or "").strip()
    if verify_state in {"已核", "已核验", "已核实", "核验通过", "verified", "VERIFIED"}:
        return True
    return str(row.get("status", "")) == "已确认"


def photo_pending_verification(row: dict[str, Any]) -> bool:
    """迟到照片是否仍待核 / 未同步。"""
    if str(row.get("同步状态", "")) == "待同步":
        return True
    verify_state = str(row.get("核验状态", "") or "").strip()
    if verify_state in {"待核", "待核验", "pending", "PENDING", ""}:
        return str(row.get("status", "")) != "已确认" or verify_state != "已核"
    return str(row.get("status", "")) in {"草稿", "待确认"}


def _wrap_cjk(text: str, width: int = 24) -> list[str]:
    text = str(text or "")
    lines: list[str] = []
    for raw_line in text.splitlines() or [""]:
        line = ""
        count = 0
        for ch in raw_line:
            line += ch
            # 全角字符按 1 个宽度计，ASCII 按 0.5 粗估
            count += 1 if ord(ch) > 0x2E7F else 0.55
            if count >= width:
                lines.append(line)
                line = ""
                count = 0
        if line or not lines:
            lines.append(line)
    return lines or [""]


class MobilePackService(BaseModuleService):
    MODULE = PACKAGE_MODULE
    ENTITY = "移动查验包"
    LIST_FIELDS = [
        "查验包编号", "案件编号", "整改单编号", "状态", "出具人",
        "签收人", "出具时间", "材料份数", "登记编号", "负责人",
        "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["查验包编号", "案件编号"]
    STATUS_ORDER = ["草稿", "已出具", "已撤回"]
    ACTION_RULES = {"撤回查验包": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回查验包"]

    # ───────────────────────── 案件解析 ─────────────────────────

    def resolve_case(self, case_ref: str | int) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """按内部 id 或案件编号解析案件；同号码多案时优先已签收/已确认者。

        返回 (案件行, 同号码候选列表)。调用方应优先使用内部 id，
        以便在「号码相同的另案」场景下精确锁定实际采用的案件。
        """
        ref = str(case_ref).strip()
        rows = store.rows(POLLUTION_MODULE)
        if ref.isdigit():
            by_id = next((r for r in rows if int(r.get("id", -1)) == int(ref)), None)
            if by_id is not None:
                return by_id, []
        exact = [r for r in rows if str(r.get("登记编号", "")).strip() == ref]
        if len(exact) == 1:
            return exact[0], exact
        if len(exact) > 1:
            signed = [r for r in exact if r.get("签收人")]
            confirmed = [r for r in signed if r.get("status") == "已确认"] or signed
            chosen = (confirmed or exact)[0]
            return chosen, exact
        # 兼容传入中文/描述片段的情况
        fuzzy = [r for r in rows if ref in str(r.get("登记编号", "")) or ref in str(r.get("事件描述", ""))]
        if len(fuzzy) == 1:
            return fuzzy[0], fuzzy
        return None, exact or fuzzy

    def _resolve(self, case_ref: str | int) -> tuple[dict[str, Any] | None, str]:
        case, candidates = self.resolve_case(case_ref)
        if case is None:
            return None, f"未找到污染案件：{case_ref}（请使用案件ID或登记编号，如 5 / POLL-0005）"
        if len(candidates) > 1:
            ids = "、".join(f"#{r.get('id')}({r.get('登记编号')})" for r in candidates)
            # 不阻断：已按签收/确认优先级选定，但把歧义带回给调用方
            case["_number_candidates"] = candidates
            case["_number_ambiguous"] = ids
        return case, ""

    # ───────────────────────── 材料归集 ─────────────────────────

    def _authoritative_pollution_sources(self, module: str, target_id: int) -> list[int]:
        refs = store.get_refs_to(module, target_id)
        return [int(r["source_id"]) for r in refs if r["source_module"] == POLLUTION_MODULE]

    def _rectifies_for_case(self, case: dict[str, Any]) -> list[dict[str, Any]]:
        cid = int(case["id"])
        case_no = str(case.get("登记编号", ""))
        found: dict[int, dict[str, Any]] = {}
        for ref in store.get_refs_from(POLLUTION_MODULE, cid):
            if ref["target_module"] == RECTIFY_MODULE and ref["ref_type"] in RECTIFY_CASE_REFS:
                row = store.find(RECTIFY_MODULE, ref["target_id"])
                if row:
                    found[int(row["id"])] = row
        # 文本/编号兜底（兼容未建 cross_ref 的历史数据）
        tokens = {case_no, f"POLL-{cid:04d}", f"POLL-{cid}"}
        for row in store.rows(RECTIFY_MODULE):
            rid = int(row.get("id", 0))
            if rid in found:
                continue
            text = " ".join(str(row.get(k, "")) for k in ("备注说明", "整改事项", "案件编号", "登记编号"))
            number_hit = any(t and t in text for t in tokens) or str(row.get("案件编号", "")) == case_no
            if not number_hit:
                continue
            other_sources = [s for s in self._authoritative_pollution_sources(RECTIFY_MODULE, rid) if s != cid]
            if other_sources:
                continue  # 权威关联指向另案，同号码也不得归入
            found[rid] = row
        return [found[k] for k in sorted(found)]

    def _receipts_for_case(self, case: dict[str, Any], rectifies: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cid = int(case["id"])
        case_no = str(case.get("登记编号", ""))
        rectify_codes = {str(r.get("登记编号", "")) for r in rectifies}
        found: dict[int, dict[str, Any]] = {}
        for ref in store.get_refs_from(POLLUTION_MODULE, cid):
            if ref["target_module"] == RECEIPT_MODULE and ref["ref_type"] in RECEIPT_CASE_REFS:
                row = store.find(RECEIPT_MODULE, ref["target_id"])
                if row:
                    found[int(row["id"])] = row
        for rectify in rectifies:
            rid = int(rectify["id"])
            for ref in store.get_refs_from(RECTIFY_MODULE, rid):
                if ref["target_module"] == RECEIPT_MODULE and ref["ref_type"] in RECEIPT_RECTIFY_REFS:
                    row = store.find(RECEIPT_MODULE, ref["target_id"])
                    if row:
                        found[int(row["id"])] = row
        for row in store.rows(RECEIPT_MODULE):
            rid = int(row.get("id", 0))
            if rid in found:
                continue
            linked_case_no = str(row.get("案件编号", ""))
            linked_rectify_no = str(row.get("整改单编号", ""))
            text = " ".join(str(row.get(k, "")) for k in ("备注说明", "回执类型", "办理结果"))
            hit = (
                linked_case_no == case_no
                or linked_rectify_no in rectify_codes and linked_rectify_no
                or (case_no and case_no in text)
            )
            if not hit:
                continue
            other_sources = [s for s in self._authoritative_pollution_sources(RECEIPT_MODULE, rid) if s != cid]
            if other_sources:
                continue
            found[rid] = row
        return [found[k] for k in sorted(found)]

    def _photo_linked_to_case(self, photo_id: int, case_id: int) -> bool:
        for ref in store.get_refs_to(PHOTO_MODULE, photo_id):
            if ref["source_module"] == POLLUTION_MODULE and int(ref["source_id"]) == case_id:
                return True
        return False

    def _photos_for_case(
        self,
        case: dict[str, Any],
        rectifies: list[dict[str, Any]],
        *,
        verified_only: bool,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """返回 (入包照片材料行, 排除留痕候选)。"""
        cid = int(case["id"])
        case_no = str(case.get("登记编号", ""))
        included_ids: set[int] = set()
        included: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []

        def add_photo(row: dict[str, Any], via: str) -> None:
            pid = int(row["id"])
            if pid in included_ids:
                return
            if verified_only and not is_verified_photo(row):
                excluded.append(self._exclusion(row, "not_verified", f"照片尚未核验（{row.get('status')}），不属于已核证据"))
                return
            included_ids.add(pid)
            included.append(row)

        # 1) 权威关联：案件 -> 照片
        for ref in store.get_refs_from(POLLUTION_MODULE, cid):
            if ref["target_module"] == PHOTO_MODULE and ref["ref_type"] in PHOTO_CASE_REFS:
                row = store.find(PHOTO_MODULE, ref["target_id"])
                if row:
                    add_photo(row, f"ref:{ref['ref_type']}")
        # 2) 权威关联：本案整改单 -> 照片
        for rectify in rectifies:
            rid = int(rectify["id"])
            for ref in store.get_refs_from(RECTIFY_MODULE, rid):
                if ref["target_module"] == PHOTO_MODULE and ref["ref_type"] in PHOTO_RECTIFY_REFS:
                    row = store.find(PHOTO_MODULE, ref["target_id"])
                    if row:
                        add_photo(row, f"ref:{ref['ref_type']}")

        # 3) 编号/文本兜底扫描；同号码但权威指向另案的照片必须排除
        for row in store.rows(PHOTO_MODULE):
            pid = int(row.get("id", 0))
            if pid in included_ids:
                continue
            number_signal = any(str(row.get(k, "") or "") == case_no for k in CASE_NO_FIELDS)
            text = " ".join(str(row.get(k, "")) for k in ("备注说明", "图片描述", "登记编号", "案件编号"))
            token_signal = bool(case_no and case_no in text) or f"POLL-{cid:04d}" in text
            if not (number_signal or token_signal):
                continue
            other_case_ids = [
                int(r["source_id"])
                for r in store.get_refs_to(PHOTO_MODULE, pid)
                if r["source_module"] == POLLUTION_MODULE and int(r["source_id"]) != cid
            ]
            if other_case_ids:
                excluded.append(
                    self._exclusion(
                        row,
                        "same_number_linked_other_case",
                        f"号码与本案 {case_no} 相同，但权威关联指向另案案件ID {other_case_ids}，不得混入",
                        linked_case_ids=other_case_ids,
                    )
                )
                continue
            add_photo(row, "case_number")
        return sorted(included, key=lambda r: int(r.get("id", 0))), excluded

    @staticmethod
    def _exclusion(row: dict[str, Any], reason: str, message: str, linked_case_ids: list[int] | None = None) -> dict[str, Any]:
        return {
            "module": PHOTO_MODULE,
            "id": int(row.get("id", 0)),
            "code": row_code(row),
            "title": row.get("图片描述") or row.get("拍摄位置") or "",
            "reason": reason,
            "reason_label": {
                "same_number_linked_other_case": "同号码另案图，已排除",
                "not_verified": "未核照片，暂不入包",
                "not_linked": "与本案无权威关联",
            }.get(reason, reason),
            "message": message,
            "linked_case_ids": linked_case_ids or [],
        }

    def collect_materials(
        self,
        case: dict[str, Any],
        *,
        verified_only: bool = True,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """归集本案成套材料，返回 (材料清单, 排除留痕, 整改单列表)。"""
        rectifies = self._rectifies_for_case(case)
        receipts = self._receipts_for_case(case, rectifies)
        photos, excluded = self._photos_for_case(case, rectifies, verified_only=verified_only)

        materials: list[dict[str, Any]] = []
        for row in rectifies:
            materials.append(self._material(KIND_RECTIFY, RECTIFY_MODULE, row,
                                            title=row.get("整改事项", ""),
                                            signer=row.get("负责人", ""),
                                            issued_at=str(row.get("整改期限", "") or "")))
        for row in receipts:
            materials.append(self._material(KIND_RECEIPT, RECEIPT_MODULE, row,
                                            title=f"{row.get('回执类型', '办理回执')}：{row.get('办理结果', '')}",
                                            signer=row.get("签收人") or row.get("办理人", ""),
                                            issued_at=str(row.get("出具时间", "") or "")))
        for row in photos:
            materials.append(self._material(KIND_PHOTO, PHOTO_MODULE, row,
                                            title=str(row.get("图片描述", "") or row.get("拍摄位置", "")),
                                            signer=row.get("负责人", ""),
                                            issued_at=str(row.get("拍摄时间", "") or "")))
        materials.sort(key=lambda m: (KIND_ORDER[m["kind"]], int(m["id"])))
        return materials, excluded, rectifies

    @staticmethod
    def _material(kind: str, module: str, row: dict[str, Any], *, title: str, signer: str, issued_at: str) -> dict[str, Any]:
        code = row_code(row, "回执编号", "待办编号")
        return {
            "kind": kind,
            "kind_label": KIND_LABELS[kind],
            "module": module,
            "id": int(row.get("id", 0)),
            "code": code,
            "title": str(title or ""),
            "status": str(row.get("status", "") or ""),
            "verify_state": str(row.get("核验状态", "") or row.get("验收结果", "") or ""),
            "verified": is_verified_photo(row) if kind == KIND_PHOTO else str(row.get("status", "")) == "已确认",
            "signer": str(signer or ""),
            "issued_at": issued_at,
            "sha256": sha256_hex(canonical_json(row)),
            "record": row,
        }

    # ───────────────────────── 出具查验包 ─────────────────────────

    def build_package(
        self,
        case_ref: str | int,
        *,
        issued_by: str | None = None,
        receiver: str | None = None,
        shift_from: str | None = None,
        shift_to: str | None = None,
        remark: str | None = None,
        issued_at: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        case, err = self._resolve(case_ref)
        if case is None:
            return None, err
        case = dict(case)  # 去掉临时歧义键前先复制
        ambiguous = case.pop("_number_candidates", None)
        ambiguous_note = case.pop("_number_ambiguous", None)

        ts = issued_at or now_text()
        signer = str(case.get("签收人") or case.get("负责人") or "")
        from_person = shift_from or str(case.get("负责人", "") or "")
        to_person = shift_to or receiver or signer or ""
        issuer = issued_by or from_person or signer

        materials, excluded, rectifies = self.collect_materials(case)
        primary_rectify = rectifies[0] if rectifies else None
        case_no = str(case.get("登记编号", ""))

        package_id = self._new_package_id(case_no, ts)
        manifest: dict[str, Any] = {
            "schema": "watershed-mobile-inspection-pack/1.0",
            "package_id": package_id,
            "package_no": package_id,
            "status": "已出具",
            "issued_at": ts,
            "issued_by": issuer,
            "case_signer": signer,
            "case_signed_at": str(case.get("签收时间", "") or ""),
            "shift": {
                "from_person": from_person,
                "to_person": to_person,
                "handover_note": "现场换班：交班人导出移动查验包发给接手人，接手人在河岸按本清单查验",
            },
            "case": {
                "case_id": int(case["id"]),
                "case_no": case_no,
                "title": str(case.get("事件描述", "")),
                "location": str(case.get("发现位置", "")),
                "pollution_type": str(case.get("污染类型", "")),
                "case_status": str(case.get("status", "")),
                "signer": signer,
                "signed_at": str(case.get("签收时间", "") or ""),
                "number_ambiguous": ambiguous_note or "",
            },
            "primary_rectify": (
                {
                    "id": int(primary_rectify["id"]),
                    "code": row_code(primary_rectify),
                    "title": str(primary_rectify.get("整改事项", "")),
                    "acceptance": str(primary_rectify.get("验收结果", "")),
                }
                if primary_rectify else None
            ),
            "material_count": len(materials),
            "materials": [self._public_material(m) for m in materials],
            "excluded_materials": excluded,
            "scope_rule": "仅收录与本案案件ID权威关联的整改单、办理回执和已核证据；号码相同的另案图按权威关联排除；本清单为出具时点冻结快照，后补照片不修改本清单。",
            "remark": remark or "",
        }
        manifest["manifest_sha256"] = sha256_hex(canonical_json({k: v for k, v in manifest.items() if k != "manifest_sha256"}))

        # 持久化台账行：manifest 原样冻结保存，之后任何业务变更都不改写它
        with store.edit(PACKAGE_MODULE):
            rows = store.rows(PACKAGE_MODULE)
            new_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            ledger = {
                "id": new_id,
                "status": "已出具",
                "pending": False,
                "abnormal": False,
                "查验包编号": package_id,
                "案件编号": case_no,
                "案件id": int(case["id"]),
                "整改单编号": row_code(primary_rectify) if primary_rectify else "",
                "状态": "已出具",
                "出具人": issuer,
                "签收人": signer,
                "接手人": to_person,
                "出具时间": ts,
                "材料份数": len(materials),
                "清单哈希": manifest["manifest_sha256"][:16],
                "manifest": manifest,
                "登记编号": package_id,
                "负责人": issuer,
                "生效版本": "v1.0",
                "备注说明": f"移动查验包已出具：{len(materials)}份材料，清单哈希{manifest['manifest_sha256'][:12]}",
            }
            rows.append(ledger)

        # 自动生成「换班复核」待办，供整改督办消费本包办理
        todo = self._create_todo(
            todo_type="换班复核",
            case=case,
            rectify=primary_rectify,
            package_id=package_id,
            assignee=to_person or signer,
            created_at=ts,
            reason=f"现场换班复核：{from_person} 交班，{to_person or signer} 接手查验整改单与已核照片",
            materials=materials,
            extra={"package_id": package_id},
        )
        manifest["shift_todo_id"] = todo.get("待办编号")
        return manifest, f"移动查验包 {package_id} 已出具，冻结 {len(materials)} 份材料并生成换班复核待办 {todo.get('待办编号')}"

    @staticmethod
    def _public_material(m: dict[str, Any]) -> dict[str, Any]:
        """对外/入清单的材料视图：保留完整记录以便离线成套打开。"""
        return {
            "kind": m["kind"],
            "kind_label": m["kind_label"],
            "module": m["module"],
            "id": m["id"],
            "code": m["code"],
            "title": m["title"],
            "status": m["status"],
            "verify_state": m["verify_state"],
            "verified": m["verified"],
            "signer": m["signer"],
            "issued_at": m["issued_at"],
            "sha256": m["sha256"],
            "record": m["record"],
        }

    def _new_package_id(self, case_no: str, ts: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9_-]", "", case_no) or "CASE"
        stamp = ts.replace("-", "").replace(":", "").replace(" ", "")[:14]
        for _ in range(5):
            pid = f"MIP-{safe}-{stamp}-{secrets.token_hex(2).upper()}"
            if not self.get_package_row(pid):
                return pid
        return f"MIP-{safe}-{stamp}-{secrets.token_hex(4).upper()}"

    # ───────────────────────── 包读取 ─────────────────────────

    def get_package_row(self, package_ref: str) -> dict[str, Any] | None:
        ref = str(package_ref)
        for row in store.rows(PACKAGE_MODULE):
            if row.get("查验包编号") == ref or row.get("登记编号") == ref or str(row.get("id")) == ref:
                return row
        return None

    def get_package(self, package_ref: str) -> dict[str, Any] | None:
        row = self.get_package_row(package_ref)
        return row.get("manifest") if row else None

    def list_packages(self) -> list[dict[str, Any]]:
        items = []
        for row in sorted(store.rows(PACKAGE_MODULE), key=lambda r: int(r.get("id", 0)), reverse=True):
            manifest = row.get("manifest") or {}
            items.append({
                "id": row.get("id"),
                "package_id": row.get("查验包编号"),
                "case_id": row.get("案件id"),
                "case_no": row.get("案件编号"),
                "rectify_no": row.get("整改单编号"),
                "status": row.get("status"),
                "issued_by": row.get("出具人"),
                "signer": row.get("签收人"),
                "receiver": row.get("接手人"),
                "issued_at": row.get("出具时间"),
                "material_count": row.get("材料份数", manifest.get("material_count")),
                "manifest_sha256": manifest.get("manifest_sha256", row.get("清单哈希")),
                "last_review": row.get("last_review"),
            })
        return items

    # ───────────────────────── 迟到补交照片 ─────────────────────────

    def submit_late_photo(
        self,
        case_ref: str | int,
        values: dict[str, Any] | None = None,
        *,
        package_id: str | None = None,
        sync_state: str = "synced",
        submitted_by: str | None = None,
        arrived_at: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        values = values or {}
        case, err = self._resolve(case_ref)
        if case is None:
            return None, err
        cid = int(case["id"])
        ts = arrived_at or now_text()
        pending_sync = str(sync_state or "synced").lower() in {"pending", "待同步", "未同步"}

        with store.edit(PHOTO_MODULE):
            rows = store.rows(PHOTO_MODULE)
            pid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            code = str(values.get("登记编号") or f"PHOT-{pid:04d}")
            photo: dict[str, Any] = {
                "id": pid,
                "status": "待确认",
                "pending": True,
                "abnormal": False,
                "拍摄位置": values.get("拍摄位置") or case.get("发现位置", ""),
                "拍摄时间": values.get("拍摄时间") or ts[:10],
                "图片描述": values.get("图片描述") or "现场人员迟到补交的整改后照片",
                "分类标签": values.get("分类标签") or "污染事件",
                "登记编号": code,
                "负责人": submitted_by or values.get("负责人") or case.get("负责人", ""),
                "生效版本": "v1.0",
                "案件编号": case.get("登记编号", ""),
                "核验状态": "待核",
                "同步状态": "待同步" if pending_sync else "已同步",
                "补证类型": "整改后照片",
                "迟到补交": True,
                "到达时间": ts,
                "关联查验包": package_id or "",
                "备注说明": values.get("备注说明")
                or f"查验包 {package_id or '（未关联）'} 下载期间迟到补交的整改后照片；不修改已出具清单",
            }
            # 允许调用方显式覆盖核验/同步状态（用于演练“仍未同步”）
            for key in ("status", "核验状态", "同步状态", "拍摄时间", "拍摄位置", "图片描述", "负责人"):
                if values.get(key) not in (None, ""):
                    photo[key] = values[key]
            rows.append(photo)

        store.link_ref(PHOTO_MODULE, pid, POLLUTION_MODULE, cid, "photo_of_pollution")
        rectifies = self._rectifies_for_case(case)
        primary_rectify = rectifies[0] if rectifies else None
        if primary_rectify:
            store.link_ref(PHOTO_MODULE, pid, RECTIFY_MODULE, int(primary_rectify["id"]), "late_evidence")

        todo = self._ensure_supplement_todo(
            case=case,
            rectify=primary_rectify,
            photo=photo,
            package_id=package_id,
            created_at=ts,
        )
        return (
            {"photo": photo, "todo": todo, "package_id": package_id or "", "arrived_at": ts,
             "pending_sync": pending_sync},
            f"迟到补交照片 {code} 已到达本案并登记，补验待办 {todo.get('待办编号')} 已生成；已交付查验包清单不变",
        )

    # ───────────────────────── 查验待办 ─────────────────────────

    def _create_todo(
        self,
        *,
        todo_type: str,
        case: dict[str, Any],
        rectify: dict[str, Any] | None,
        package_id: str,
        assignee: str,
        created_at: str,
        reason: str,
        materials: list[dict[str, Any]] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with store.edit(TODO_MODULE):
            rows = store.rows(TODO_MODULE)
            tid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            codes = "、".join(m["code"] for m in (materials or []))
            todo = {
                "id": tid,
                "status": "待处理",
                "pending": True,
                "abnormal": False,
                "待办编号": f"TODO-{tid:04d}",
                "待办类型": todo_type,
                "案件编号": case.get("登记编号", ""),
                "案件id": int(case["id"]),
                "整改单编号": row_code(rectify) if rectify else "",
                "查验包编号": package_id,
                "关联材料": codes,
                "责任人": assignee,
                "创建时间": created_at,
                "处理时间": "",
                "原因说明": reason,
                "登记编号": f"TODO-{tid:04d}",
                "负责人": assignee,
                "生效版本": "v1.0",
                "备注说明": f"移动查验包 {package_id} 自动生成",
            }
            if extra:
                todo.update(extra)
            rows.append(todo)
            return todo

    def _ensure_supplement_todo(
        self,
        *,
        case: dict[str, Any],
        rectify: dict[str, Any] | None,
        photo: dict[str, Any],
        package_id: str | None,
        created_at: str,
    ) -> dict[str, Any]:
        pid = int(photo["id"])
        code = str(photo.get("登记编号", ""))
        for row in store.rows(TODO_MODULE):
            if row.get("待办类型") != "补验" or row.get("status") == "已完成":
                continue
            if row.get("关联照片id") == pid or code in str(row.get("关联材料", "")):
                return row
        return self._create_todo(
            todo_type="补验",
            case=case,
            rectify=rectify,
            package_id=package_id or str(photo.get("关联查验包", "") or ""),
            assignee=str(case.get("签收人") or case.get("负责人") or "王河长"),
            created_at=created_at,
            reason=f"迟到证据 {code}（{photo.get('图片描述', '整改后照片')}）需另行补验；不并入已出具查验包",
            materials=[{"code": code}],
            extra={"关联照片id": pid, "关联照片编号": code},
        )

    def verify_supplement(
        self, todo_ref: str | int, *, reviewer: str | None = None, note: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        todo = next(
            (r for r in store.rows(TODO_MODULE)
             if str(r.get("id")) == str(todo_ref) or r.get("待办编号") == str(todo_ref) or r.get("登记编号") == str(todo_ref)),
            None,
        )
        if todo is None:
            return None, f"查验待办 {todo_ref} 不存在"
        ts = now_text()
        photo = None
        updated_todo = todo
        with store.edit(TODO_MODULE):
            target = store.find(TODO_MODULE, int(todo["id"]))
            target["status"] = "已完成"
            target["pending"] = False
            target["处理时间"] = ts
            if reviewer:
                target["处理人"] = reviewer
            target["补验结论"] = note or "迟到证据补验通过"
            photo_id = target.get("关联照片id")
            updated_todo = target
        if photo_id:
            with store.edit(PHOTO_MODULE):
                photo = store.find(PHOTO_MODULE, int(photo_id))
                if photo is not None:
                    photo["status"] = "已确认"
                    photo["pending"] = False
                    photo["核验状态"] = "已核"
                    photo["同步状态"] = "已同步"
        return (
            {"todo": updated_todo, "photo": photo, "reviewed_at": ts},
            f"补验待办 {todo.get('待办编号')} 已完成，迟到照片已核验入卷；原查验包清单保持不变",
        )

    # ───────────────────────── 换班复核（整改督办消费查验包） ─────────────────────────

    def shift_review(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        package_id = payload.get("package_id") or payload.get("pack_id") or payload.get("查验包编号")
        if not package_id:
            return None, "提交换班复核必须携带移动查验包编号 package_id"
        row = self.get_package_row(str(package_id))
        if row is None:
            return None, f"移动查验包 {package_id} 不存在或未出具，请先在移动查验中生成并下载"
        manifest = row.get("manifest") or {}
        reviewer = str(payload.get("reviewer") or payload.get("reviewer_name") or payload.get("复核人") or "王河长")
        note = str(payload.get("note") or payload.get("remark") or payload.get("备注") or "")
        ts = now_text()

        case_id = int(manifest.get("case", {}).get("case_id") or row.get("案件id") or 0)
        case_no = str(manifest.get("case", {}).get("case_no") or row.get("案件编号") or "")
        case = store.find(POLLUTION_MODULE, case_id) if case_id else None

        # 包内材料与当前状态逐项核对（成套一致性）
        current_materials, _, current_rectifies = self.collect_materials(case) if case else ([], [], [])
        current_index = {(m["kind"], m["id"]): m for m in current_materials}
        checks: list[dict[str, Any]] = []
        consistent = True
        for m in manifest.get("materials", []):
            cur = current_index.get((m["kind"], int(m["id"])))
            if cur is None:
                state = "缺失"
                consistent = False
            elif cur["sha256"] == m["sha256"] and cur["verified"] == m["verified"]:
                state = "一致"
            else:
                state = "状态变化"
                consistent = False
            checks.append({
                "kind": m["kind"], "kind_label": m["kind_label"], "code": m["code"],
                "title": m["title"], "package_status": m["status"],
                "current_status": cur["status"] if cur else None,
                "material_state": state,
                "sha256_match": bool(cur and cur["sha256"] == m["sha256"]),
            })

        # 迟到证据：本案权威关联、但不在冻结清单中的照片。
        # 与本次查验包的关系：下载窗口内补交时会写入「关联查验包」；
        # 明确绑定到另一份查验包的补交不归本次复核，避免跨班次要约混淆。
        package_codes = {m["code"] for m in manifest.get("materials", [])}
        package_id_str = str(package_id)
        late_materials: list[dict[str, Any]] = []
        for photo in store.rows(PHOTO_MODULE):
            pid = int(photo.get("id", 0))
            code = row_code(photo)
            if code in package_codes:
                continue
            bound_package = str(photo.get("关联查验包", "") or "")
            if bound_package and bound_package != package_id_str:
                continue
            linked = self._photo_linked_to_case(pid, case_id) if case_id else False
            is_late = bool(photo.get("迟到补交")) or bool(photo.get("补证类型")) or \
                str(photo.get("到达时间", "")) >= str(manifest.get("issued_at", ""))
            if not (linked or is_late or bound_package == package_id_str):
                continue
            pending = photo_pending_verification(photo)
            late_materials.append({
                "kind": KIND_PHOTO, "kind_label": KIND_LABELS[KIND_PHOTO],
                "module": PHOTO_MODULE, "id": pid, "code": code,
                "title": str(photo.get("图片描述", "") or ""),
                "status": str(photo.get("status", "")),
                "verify_state": str(photo.get("核验状态", "") or ""),
                "sync_state": str(photo.get("同步状态", "已同步")),
                "arrived_at": str(photo.get("到达时间", "") or ""),
                "late": True, "pending_verification": pending,
                "linked_to_case": linked,
            })

        pending_materials = [m for m in late_materials if m["pending_verification"]]
        sync_pending = [m for m in pending_materials if m["sync_state"] == "待同步"]

        # 路由决策：等待 vs 另一条补验待办
        supplement_todos: list[dict[str, Any]] = []
        if sync_pending:
            decision = "waiting_sync"
            routing_action = "wait"
            should_wait = True
            label = "迟到证据尚未同步到服务器：应等待证据同步到达后再核验，本次换班复核按已下载查验包办理"
        elif pending_materials:
            decision = "routed_supplement"
            routing_action = "supplement_todo"
            should_wait = False
            label = "迟到证据已到达但仍待核：换班复核按查验包成套材料办理，迟到照片转「查验待办-补验」另行补验"
            rectify = current_rectifies[0] if current_rectifies else self._manifest_primary_rectify(manifest)
            for lm in pending_materials:
                photo = store.find(PHOTO_MODULE, int(lm["id"]))
                if photo is not None and case is not None:
                    todo = self._ensure_supplement_todo(
                        case=case, rectify=rectify, photo=photo,
                        package_id=str(package_id), created_at=ts,
                    )
                    supplement_todos.append(todo)
        else:
            decision = "review_passed"
            routing_action = "none"
            should_wait = False
            label = "查验包材料成套一致，且无待核迟到证据，换班复核通过"

        # 完结/更新换班复核待办
        review_todo = self._close_shift_todo(str(package_id), reviewer, ts, decision, label, note)
        primary_rectify = self._manifest_primary_rectify(manifest)
        rectify_id = int((primary_rectify or {}).get("id") or 0)
        rectify_no = (primary_rectify or {}).get("code", "") or row.get("整改单编号", "")
        if rectify_id:
            self._annotate_rectify(rectify_id, str(package_id), reviewer, ts, decision, label)

        # 台账行记录复核结果（不触碰 manifest 冻结快照）
        with store.edit(PACKAGE_MODULE):
            pkg = self.get_package_row(str(package_id))
            if pkg is not None:
                pkg["last_review"] = {
                    "review_id": review_todo.get("待办编号") if review_todo else f"REV-{ts}",
                    "decision": decision,
                    "reviewer": reviewer,
                    "reviewed_at": ts,
                    "pending_count": len(pending_materials),
                    "adopted_case_no": case_no,
                }

        result = {
            "ok": True,
            "message": label,
            "review_id": review_todo.get("待办编号") if review_todo else f"REV-{ts}",
            "decision": decision,
            "decision_label": {
                "waiting_sync": "等待迟到证据同步",
                "routed_supplement": "已转补验待办",
                "review_passed": "换班复核通过",
            }[decision],
            "should_wait": should_wait,
            "routing": {
                "action": routing_action,
                "label": label,
                "todo_codes": [t.get("待办编号") for t in supplement_todos],
                "todo_ids": [t.get("id") for t in supplement_todos],
                "path": "/inspection_todo",
            },
            "package_id": str(package_id),
            "manifest_sha256": manifest.get("manifest_sha256", ""),
            "package_consistent": consistent,
            "adopted_case_id": case_id,
            "adopted_case_no": case_no,
            "adopted_case_title": manifest.get("case", {}).get("title", ""),
            "rectify_id": rectify_id or None,
            "rectify_no": rectify_no,
            "reviewer": reviewer,
            "reviewed_at": ts,
            "note": note,
            "material_checks": checks,
            "package_material_count": len(manifest.get("materials", [])),
            "late_materials": late_materials,
            "pending_materials": pending_materials,
            "pending_count": len(pending_materials),
            "supplement_todos": supplement_todos,
            "shift_todo": review_todo,
        }
        return result, label

    @staticmethod
    def _manifest_primary_rectify(manifest: dict[str, Any]) -> dict[str, Any] | None:
        primary = manifest.get("primary_rectify")
        if primary:
            return {"id": primary.get("id"), "code": primary.get("code")}
        for m in manifest.get("materials", []):
            if m.get("kind") == KIND_RECTIFY:
                return {"id": m["id"], "code": m["code"]}
        return None

    def _close_shift_todo(self, package_id: str, reviewer: str, ts: str,
                          decision: str, label: str, note: str) -> dict[str, Any] | None:
        todo = next(
            (r for r in store.rows(TODO_MODULE)
             if r.get("待办类型") == "换班复核" and r.get("查验包编号") == package_id),
            None,
        )
        if todo is None:
            return None
        with store.edit(TODO_MODULE):
            target = store.find(TODO_MODULE, int(todo["id"]))
            target["status"] = "已完成"
            target["pending"] = False
            target["处理时间"] = ts
            target["复核人"] = reviewer
            target["复核结论"] = label
            target["复核决策"] = decision
            if note:
                target["备注说明"] = f"{target.get('备注说明', '')}；复核备注：{note}"
        return store.find(TODO_MODULE, int(todo["id"]))

    def _annotate_rectify(self, rectify_id: int, package_id: str, reviewer: str,
                          ts: str, decision: str, label: str) -> None:
        with store.edit(RECTIFY_MODULE):
            rectify = store.find(RECTIFY_MODULE, rectify_id)
            if rectify is None:
                return
            rectify["移动查验包编号"] = package_id
            rectify["换班复核人"] = reviewer
            rectify["换班复核时间"] = ts
            rectify["换班复核结论"] = label
            rectify["换班复核决策"] = decision
            rectify["验收结果"] = {
                "waiting_sync": "等待迟到证据同步",
                "routed_supplement": "待补验（迟到证据）",
                "review_passed": "换班复核通过",
            }.get(decision, rectify.get("验收结果", ""))

    # ───────────────────────── 案件状态（前端轮询/待核可见） ─────────────────────────

    def case_status(self, case_ref: str | int) -> tuple[dict[str, Any] | None, str]:
        case, err = self._resolve(case_ref)
        if case is None:
            return None, err
        materials, excluded, rectifies = self.collect_materials(case)
        cid = int(case["id"])
        late: list[dict[str, Any]] = []
        for photo in store.rows(PHOTO_MODULE):
            pid = int(photo.get("id", 0))
            linked = self._photo_linked_to_case(pid, cid)
            if not linked and not photo.get("迟到补交"):
                continue
            pending = photo_pending_verification(photo)
            late.append({
                "id": pid, "code": row_code(photo),
                "title": photo.get("图片描述", ""),
                "status": photo.get("status", ""),
                "verify_state": photo.get("核验状态", ""),
                "sync_state": photo.get("同步状态", "已同步"),
                "arrived_at": photo.get("到达时间", ""),
                "pending_verification": pending,
            })
        packages = [p for p in self.list_packages() if p.get("case_id") == cid]
        return {
            "case_id": cid,
            "case_no": case.get("登记编号", ""),
            "signer": case.get("签收人") or case.get("负责人", ""),
            "rectifies": [{"id": int(r["id"]), "code": row_code(r), "acceptance": r.get("验收结果", "")} for r in rectifies],
            "verified_materials": [{"kind": m["kind"], "code": m["code"], "title": m["title"]} for m in materials],
            "excluded": excluded,
            "late_materials": late,
            "pending_materials": [m for m in late if m["pending_verification"]],
            "latest_package": packages[0] if packages else None,
        }, "ok"

    # ───────────────────────── 交付物渲染 ─────────────────────────

    def render_bundle_json(self, manifest: dict[str, Any]) -> bytes:
        return json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

    def render_package_zip(self, manifest: dict[str, Any], *, delay_ms: int = 0) -> bytes:
        if delay_ms:
            time.sleep(max(0, min(int(delay_ms), 30_000)) / 1000.0)
        buffer = io.BytesIO()
        checksums: list[str] = []

        def add_member(zf: zipfile.ZipFile, name: str, data: bytes) -> None:
            zf.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
            checksums.append(f"{sha256_hex(data)}  {name}")

        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            add_member(zf, "manifest.json", self.render_bundle_json(manifest))

            # 单据：整改单
            for m in manifest.get("materials", []):
                rec = m.get("record", {})
                if m["kind"] == KIND_RECTIFY:
                    base = f"documents/整改单_{m['code']}"
                    add_member(zf, base + ".json", json.dumps(rec, ensure_ascii=False, indent=2).encode("utf-8"))
                    add_member(zf, base + ".html", self._record_html("整改单", m, rec).encode("utf-8"))
                elif m["kind"] == KIND_RECEIPT:
                    base = f"documents/办理回执_{m['code']}"
                    add_member(zf, base + ".json", json.dumps(rec, ensure_ascii=False, indent=2).encode("utf-8"))
                    add_member(zf, base + ".html", self._record_html("办理回执", m, rec).encode("utf-8"))
                elif m["kind"] == KIND_PHOTO:
                    base = f"evidence/{m['code']}_{m['id']}"
                    svg = self._photo_svg(m)
                    add_member(zf, base + ".svg", svg.encode("utf-8"))
                    add_member(zf, base + ".json", json.dumps(rec, ensure_ascii=False, indent=2).encode("utf-8"))

            add_member(zf, "查验包说明.html", self._package_overview_html(manifest).encode("utf-8"))
            add_member(zf, "README.txt", self._readme_text(manifest).encode("utf-8"))
            add_member(zf, "checksums.sha256", ("\n".join(checksums) + "\n").encode("utf-8"))
        return buffer.getvalue()

    @staticmethod
    def _readme_text(manifest: dict[str, Any]) -> str:
        return (
            "移动查验包（水域生态巡护记录）\n"
            f"查验包编号：{manifest.get('package_id')}\n"
            f"案件编号：{manifest.get('case', {}).get('case_no')}（案件ID {manifest.get('case', {}).get('case_id')}）\n"
            f"出具时间：{manifest.get('issued_at')}\n"
            f"案件签收人：{manifest.get('case_signer')}\n"
            f"材料份数：{manifest.get('material_count')}\n"
            f"清单哈希：{manifest.get('manifest_sha256')}\n\n"
            "目录说明：\n"
            "  manifest.json            出具时点冻结清单（含每份材料哈希与完整记录）\n"
            "  查验包说明.html           双击即可离线打开的成套查验书（含证据图）\n"
            "  documents/               本案整改单、办理回执（JSON + 可打印 HTML）\n"
            "  evidence/                本案已核证据照片（SVG 影像卡 + 元数据 JSON）\n"
            "  checksums.sha256         包内全部文件 SHA-256 校验和\n\n"
            "完整性约定：本包仅含与本案案件ID权威关联的材料；号码相同的另案图已排除。\n"
            "出具之后迟到补交的照片不修改本清单，须通过「查验待办-补验」另行核验。\n"
        )

    @staticmethod
    def _photo_svg(material: dict[str, Any]) -> str:
        r = material.get("record", {})
        code = material["code"]
        digest = sha256_hex(code + str(material["id"]))
        hue = int(digest[:2], 16)
        band = f"hsl({hue}, 32%, 38%)"
        band_dark = f"hsl({hue}, 36%, 26%)"
        lines = [
            ("案件编号", str(r.get("案件编号") or "")),
            ("照片编号", code),
            ("拍摄位置", str(r.get("拍摄位置") or "")),
            ("拍摄时间", str(r.get("拍摄时间") or "")),
            ("图片描述", str(r.get("图片描述") or "")),
            ("拍摄人", str(r.get("负责人") or "")),
            ("核验状态", str(r.get("核验状态") or r.get("status") or "")),
        ]
        text_y = 150
        svg_parts = [
            '<svg xmlns="http://www.w3.org/2000/svg" width="860" height="560" viewBox="0 0 860 560" font-family="PingFang SC, Microsoft YaHei, Noto Sans CJK SC, sans-serif">',
            '<rect width="860" height="560" fill="#eef3ef"/>',
            '<rect x="0" y="0" width="860" height="84" fill="%s"/>' % band,
            f'<text x="36" y="54" font-size="32" fill="#ffffff" font-weight="700">现场证据照片 · 移动查验包固化件</text>',
            f'<text x="824" y="52" font-size="18" fill="#dfe9e3" text-anchor="end">{html_escape(code)}</text>',
            '<rect x="36" y="112" width="788" height="330" rx="10" fill="#ffffff" stroke="#cfdbd5" stroke-width="2"/>',
            f'<rect x="36" y="112" width="788" height="10" rx="5" fill="{band_dark}"/>',
        ]
        y = 168
        for label, value in lines:
            svg_parts.append(f'<text x="64" y="{y}" font-size="20" fill="#50665e">{html_escape(label)}：</text>')
            wrapped = _wrap_cjk(value, width=30)
            for i, wline in enumerate(wrapped[:2]):
                svg_parts.append(
                    f'<text x="180" y="{y + i * 28}" font-size="21" fill="#1f2937">{html_escape(wline)}</text>'
                )
            y += max(34, len(wrapped[:2]) * 28 + 10)
        # 占位影像图形（确定性色块，代表照片本体；真实照片以同一固化清单哈希绑定）
        svg_parts.append(f'<rect x="64" y="452" width="300" height="72" rx="8" fill="{band}" opacity="0.85"/>')
        svg_parts.append(f'<text x="214" y="496" font-size="20" fill="#ffffff" text-anchor="middle">证据影像 {html_escape(code)}</text>')
        stamp = "已核" if material.get("verified") else "待核"
        stamp_color = "#175849" if material.get("verified") else "#b45309"
        svg_parts.append(
            f'<g transform="translate(660,452) rotate(-12)"><rect x="0" y="0" width="150" height="72" rx="8" '
            f'fill="none" stroke="{stamp_color}" stroke-width="5"/>'
            f'<text x="75" y="50" font-size="38" fill="{stamp_color}" text-anchor="middle" font-weight="700">{stamp}</text></g>'
        )
        svg_parts.append("</svg>")
        return "".join(svg_parts)

    def _record_html(self, kind_label: str, material: dict[str, Any], rec: dict[str, Any]) -> str:
        rows_html = "".join(
            f"<tr><th>{html_escape(str(k))}</th><td>{html_escape(str(v if v is not None else ''))}</td></tr>"
            for k, v in rec.items() if not str(k).startswith("_")
        )
        return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{kind_label} {html_escape(material['code'])}</title>
<style>
body{{font-family:'PingFang SC','Microsoft YaHei',sans-serif;margin:0;background:#f2f5f0;color:#1f2937;padding:24px}}
.card{{max-width:860px;margin:0 auto;background:#fff;border:1px solid #cfdbd5;border-radius:12px;padding:28px}}
h1{{font-size:22px;margin:0 0 4px;color:#175849}}
.sub{{color:#50665e;font-size:13px;margin-bottom:18px}}
table{{width:100%;border-collapse:collapse}}
th,td{{border:1px solid #cfdbd5;padding:9px 12px;font-size:14px;text-align:left;vertical-align:top}}
th{{width:160px;background:#f6f9f7;color:#334155}}
.hash{{font-family:monospace;font-size:12px;color:#50665e;word-break:break-all}}
.foot{{margin-top:18px;font-size:12px;color:#7a8a82}}
</style></head>
<body><div class="card">
<h1>{kind_label} · {html_escape(material['code'])}</h1>
<div class="sub">所属移动查验包材料 ｜ 内容哈希 <span class="hash">{material['sha256']}</span></div>
<table>{rows_html}</table>
<div class="foot">本页为移动查验包内固化材料，离线可打开；出具后补证据不改变本记录。</div>
</div></body></html>"""

    def _package_overview_html(self, manifest: dict[str, Any]) -> str:
        case = manifest.get("case", {})
        shift = manifest.get("shift", {})
        material_rows = []
        photo_figures = []
        for m in manifest.get("materials", []):
            material_rows.append(
                "<tr>"
                f"<td>{html_escape(m['kind_label'])}</td>"
                f"<td>{html_escape(m['code'])}</td>"
                f"<td>{html_escape(m['title'] or '—')}</td>"
                f"<td>{html_escape(m['status'] or '—')}{(' / ' + html_escape(m['verify_state'])) if m.get('verify_state') else ''}</td>"
                f"<td>{html_escape(m['signer'] or '—')}</td>"
                f"<td class='hash'>{m['sha256'][:16]}…</td>"
                "</tr>"
            )
            if m["kind"] == KIND_PHOTO:
                svg_b64 = base64.b64encode(self._photo_svg(m).encode("utf-8")).decode("ascii")
                photo_figures.append(
                    "<figure class='evidence'>"
                    f"<img alt='{html_escape(m['code'])}' src='data:image/svg+xml;base64,{svg_b64}'/>"
                    f"<figcaption>{html_escape(m['code'])} ｜ {html_escape(m['title'])}</figcaption>"
                    "</figure>"
                )
        excluded_rows = "".join(
            f"<tr><td>{html_escape(e.get('code',''))}</td><td>{html_escape(e.get('title',''))}</td>"
            f"<td>{html_escape(e.get('reason_label',''))}</td><td>{html_escape(e.get('message',''))}</td></tr>"
            for e in manifest.get("excluded_materials", [])
        ) or "<tr><td colspan='4'>无</td></tr>"
        return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>移动查验包 {html_escape(manifest.get('package_id',''))}</title>
<style>
:root{{--brand:#175849;--border:#cfdbd5;--muted:#50665e}}
*{{box-sizing:border-box}}
body{{font-family:'PingFang SC','Microsoft YaHei',sans-serif;margin:0;background:#f2f5f0;color:#1f2937;padding:20px}}
.wrap{{max-width:980px;margin:0 auto}}
.hero{{background:linear-gradient(135deg,#175849,#2c7a63);color:#fff;border-radius:14px;padding:24px 26px;margin-bottom:16px}}
.hero h1{{margin:0 0 6px;font-size:24px}}
.hero .pid{{font-family:monospace;font-size:13px;opacity:.92}}
.card{{background:#fff;border:1px solid var(--border);border-radius:12px;padding:20px 22px;margin-bottom:16px}}
.card h2{{font-size:17px;margin:0 0 12px;color:var(--brand)}}
dl.meta{{display:grid;grid-template-columns:130px 1fr;gap:8px 14px;margin:0;font-size:14px}}
dl.meta dt{{color:var(--muted)}} dl.meta dd{{margin:0;word-break:break-all}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{border:1px solid var(--border);padding:8px 10px;text-align:left;vertical-align:top}}
th{{background:#f6f9f7}}
.hash{{font-family:monospace;font-size:11px;color:var(--muted)}}
.evidence{{margin:0 0 18px;border:1px solid var(--border);border-radius:10px;overflow:hidden;background:#fafcfb}}
.evidence img{{display:block;width:100%;height:auto}}
.evidence figcaption{{padding:8px 12px;font-size:13px;color:#334155}}
.badge{{display:inline-block;background:#e7f3ee;color:#175849;border:1px solid #b9d8cc;border-radius:999px;padding:2px 10px;font-size:12px;margin-left:8px}}
.notice{{background:#fff8ec;border:1px solid #ecd9ae;color:#7c5a17;border-radius:10px;padding:12px 14px;font-size:13px;line-height:1.7}}
.foot{{text-align:center;color:var(--muted);font-size:12px;padding:8px 0 24px}}
@media (max-width:640px){{dl.meta{{grid-template-columns:96px 1fr}}body{{padding:10px}}}}
</style></head>
<body><div class="wrap">
<div class="hero">
  <h1>移动查验包 · 换班证据查验书<span class="badge">离线可开 · 出具快照</span></h1>
  <div class="pid">{html_escape(manifest.get('package_id',''))} ｜ 清单哈希 {html_escape(manifest.get('manifest_sha256',''))}</div>
</div>
<section class="card"><h2>案件与签收</h2>
<dl class="meta">
  <dt>实际采用案件编号</dt><dd><strong>{html_escape(case.get('case_no',''))}</strong>（案件ID {case.get('case_id')}）</dd>
  <dt>事件描述</dt><dd>{html_escape(case.get('title',''))}</dd>
  <dt>发现位置</dt><dd>{html_escape(case.get('location',''))}</dd>
  <dt>案件状态</dt><dd>{html_escape(case.get('case_status',''))}</dd>
  <dt>签收人</dt><dd><strong>{html_escape(manifest.get('case_signer',''))}</strong>{('（签收时间 '+html_escape(manifest.get('case_signed_at',''))+'）') if manifest.get('case_signed_at') else ''}</dd>
  <dt>出具时间 / 出具人</dt><dd>{html_escape(manifest.get('issued_at',''))} ｜ {html_escape(manifest.get('issued_by',''))}</dd>
  <dt>交班 → 接手</dt><dd>{html_escape(shift.get('from_person',''))} → {html_escape(shift.get('to_person',''))}</dd>
</dl></section>
<section class="card"><h2>出具时证据清单（共 {manifest.get('material_count')} 份）</h2>
<table><thead><tr><th>类别</th><th>编号</th><th>名称</th><th>状态/核验</th><th>签收/负责人</th><th>内容哈希</th></tr></thead>
<tbody>{''.join(material_rows)}</tbody></table>
<p class="notice" style="margin-top:12px">{html_escape(manifest.get('scope_rule',''))}</p>
</section>
<section class="card"><h2>证据照片预览（{sum(1 for m in manifest.get('materials',[]) if m['kind']==KIND_PHOTO)} 张已核）</h2>{''.join(photo_figures) or '<p>无照片</p>'}</section>
<section class="card"><h2>同号/未核候选排除留痕</h2>
<table><thead><tr><th>编号</th><th>名称</th><th>排除原因</th><th>说明</th></tr></thead><tbody>{excluded_rows}</tbody></table></section>
<div class="foot">水域生态巡护记录 · 移动查验包 ｜ 本文件全部内容内联，无网络也可打开 ｜ 后补照片不修改本清单</div>
</div></body></html>"""


# 兼容别名：不同测试/调用方可能使用的命名
InspectionPackService = MobilePackService
EvidencePackService = MobilePackService

# 方法名别名：出具/生成查验包
MobilePackService.build_inspection_pack = MobilePackService.build_package  # type: ignore[attr-defined]
MobilePackService.create_package = MobilePackService.build_package  # type: ignore[attr-defined]
MobilePackService.create_mobile_pack = MobilePackService.build_package  # type: ignore[attr-defined]
MobilePackService.export_pack_zip = MobilePackService.render_package_zip  # type: ignore[attr-defined]
