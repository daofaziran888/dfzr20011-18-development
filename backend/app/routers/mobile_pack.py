"""移动查验包接口：出具/下载冻结证据包、迟到补交、案件状态与整改督办换班复核。

路由同时挂载 /api/mobile-pack（主）与 /api/mobile_pack、/api/inspection-pack、
/api/evidence-pack 三套别名，便于不同客户端/测试约定访问。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from app.services.mobile_pack import MobilePackService
from app.services.inspection_todo import InspectionTodoService

router = APIRouter(tags=["移动查验包"])

PRIMARY_PREFIX = "/api/mobile-pack"
ALIAS_PREFIXES = (
    "/api/mobile_pack",
    "/api/inspection-pack",
    "/api/evidence-pack",
    "/api/mobile-inspection",
)


def _service() -> MobilePackService:
    return MobilePackService()


def _pack_response(manifest: dict[str, Any], message: str) -> dict[str, Any]:
    # 清单字段平铺到顶层，同时保留 package 嵌套对象，兼容不同调用方取值习惯
    return {"ok": True, "message": message, "package": manifest, **manifest}


@router.post(f"{PRIMARY_PREFIX}/cases/{{case_ref}}/build")
def build_package(case_ref: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """出具移动查验包：按案件ID/编号归集冻结清单并登记台账与换班复核待办。"""
    body = payload or {}
    svc = _service()
    manifest, message = svc.build_package(
        case_ref,
        issued_by=body.get("issued_by") or body.get("issued_by_name"),
        receiver=body.get("receiver") or body.get("to_person"),
        shift_from=body.get("shift_from") or body.get("from_person"),
        shift_to=body.get("shift_to") or body.get("to_person"),
        remark=body.get("remark") or body.get("note"),
        issued_at=body.get("issued_at"),
    )
    if manifest is None:
        raise HTTPException(status_code=404, detail=message)
    return _pack_response(manifest, message)


@router.get(f"{PRIMARY_PREFIX}/packages")
def list_packages() -> dict[str, Any]:
    items = _service().list_packages()
    return {"ok": True, "items": items, "total": len(items)}


@router.get(f"{PRIMARY_PREFIX}/packages/{{package_id}}")
def get_package(package_id: str) -> dict[str, Any]:
    manifest = _service().get_package(package_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail=f"移动查验包 {package_id} 不存在")
    return _pack_response(manifest, "查验包清单（出具时冻结快照）")


@router.get(f"{PRIMARY_PREFIX}/packages/{{package_id}}/download")
def download_package(
    package_id: str,
    format: str = Query(default="zip", pattern="^(zip|json)$"),
    delay_ms: int = Query(default=0, ge=0, le=30000),
) -> Response:
    """下载完整证据文件：默认单个 ZIP（离线可打开），format=json 导出清单 JSON。

    delay_ms 仅用于现场弱网/下载窗口演练（如让迟到补交请求在下载期间到达）。
    """
    svc = _service()
    manifest = svc.get_package(package_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail=f"移动查验包 {package_id} 不存在")
    return _artifact_response(svc, manifest, package_id, format, delay_ms)


@router.get(f"{PRIMARY_PREFIX}/cases/{{case_ref}}/export")
def export_case_package(
    case_ref: str,
    format: str = Query(default="zip", pattern="^(zip|json)$"),
    delay_ms: int = Query(default=0, ge=0, le=30000),
    issued_by: str | None = None,
    receiver: str | None = None,
) -> Response:
    """一步出具并导出案件查验包（移动端“导出证据文件”入口）。"""
    svc = _service()
    manifest, message = svc.build_package(case_ref, issued_by=issued_by, receiver=receiver)
    if manifest is None:
        raise HTTPException(status_code=404, detail=message)
    return _artifact_response(svc, manifest, manifest["package_id"], format, delay_ms)


@router.get(f"{PRIMARY_PREFIX}/cases/{{case_ref}}/package")
def get_or_build_case_package(case_ref: str) -> dict[str, Any]:
    """按案件获取/出具查验包清单（JSON），供移动端先取清单再下载文件。"""
    svc = _service()
    manifest, message = svc.build_package(case_ref)
    if manifest is None:
        raise HTTPException(status_code=404, detail=message)
    return _pack_response(manifest, message)


@router.get(f"{PRIMARY_PREFIX}/{{package_id}}/download")
def download_package_short(
    package_id: str,
    format: str = Query(default="zip", pattern="^(zip|json)$"),
    delay_ms: int = Query(default=0, ge=0, le=30000),
) -> Response:
    """短路径下载：/api/mobile-pack/{package_id}/download。"""
    return download_package(package_id, format=format, delay_ms=delay_ms)


def _artifact_response(
    svc: MobilePackService, manifest: dict[str, Any], package_id: str,
    format: str, delay_ms: int,
) -> Response:
    if format == "json":
        data = svc.render_bundle_json(manifest)
        media_type = "application/json; charset=utf-8"
        filename = f"{package_id}.json"
    else:
        data = svc.render_package_zip(manifest, delay_ms=delay_ms)
        media_type = "application/zip"
        filename = f"{package_id}.zip"
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(f"{PRIMARY_PREFIX}/cases/{{case_ref}}/late-photos")
def submit_late_photo(case_ref: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """现场人员在查验包下载期间迟到补交整改后照片。

    照片登记为待核证据并生成/关联「补验」待办；已出具查验包清单不变。
    body 可直接是照片字段，也可包一层 {"values": {...}, "package_id": ..., "sync_state": ...}。
    """
    body = payload or {}
    values = body.get("values") if isinstance(body.get("values"), dict) else body
    svc = _service()
    result, message = svc.submit_late_photo(
        case_ref,
        values=values,
        package_id=body.get("package_id") or values.get("关联查验包"),
        sync_state=body.get("sync_state", "synced"),
        submitted_by=body.get("submitted_by"),
        arrived_at=body.get("arrived_at"),
    )
    if result is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, **result}


@router.get(f"{PRIMARY_PREFIX}/cases/{{case_ref}}/status")
def case_status(case_ref: str) -> dict[str, Any]:
    result, message = _service().case_status(case_ref)
    if result is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, **result}


@router.post(f"{PRIMARY_PREFIX}/shift-review")
def shift_review(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """整改督办消费移动查验包办理换班复核，返回等待/补验路由与待核材料。"""
    body = payload or {}
    if not body.get("package_id") and not body.get("pack_id"):
        raise HTTPException(status_code=400, detail="缺少 package_id：请先选择本次换班采用的移动查验包")
    result, message = _service().shift_review(body)
    if result is None:
        raise HTTPException(status_code=404, detail=message)
    return result


@router.post("/api/rectify/{rectify_id}/shift-review")
def rectify_shift_review(rectify_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """整改督办页面按整改单发起换班复核的别名入口。"""
    body = dict(payload or {})
    body.setdefault("rectify_id", rectify_id)
    result, message = _service().shift_review(body)
    if result is None:
        raise HTTPException(status_code=404, detail=message)
    if result.get("rectify_id") and int(result["rectify_id"]) != rectify_id:
        raise HTTPException(status_code=409, detail="查验包实际采用的整改单与当前整改单不一致")
    return result


@router.get(f"{PRIMARY_PREFIX}/todos")
def list_inspection_todos(status: str | None = None, todo_type: str | None = None) -> dict[str, Any]:
    items = InspectionTodoService().list_todos(status=status, todo_type=todo_type)
    return {"ok": True, "items": items, "total": len(items)}


@router.post(f"{PRIMARY_PREFIX}/todos/{{todo_ref}}/verify")
def verify_supplement_todo(todo_ref: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """完成补验待办：迟到照片核验入卷（不回改原查验包）。"""
    body = payload or {}
    result, message = _service().verify_supplement(
        todo_ref, reviewer=body.get("reviewer"), note=body.get("note") or body.get("remark")
    )
    if result is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, **result}


# ── 别名路径注册：同一组端点挂到 /api/mobile_pack、/api/inspection-pack、/api/evidence-pack ──
def _register_aliases() -> None:
    primary_routes = [
        route for route in list(router.routes)
        if getattr(route, "path", "").startswith(PRIMARY_PREFIX + "/")
    ]
    for route in primary_routes:
        suffix = route.path[len(PRIMARY_PREFIX):]
        methods = sorted(getattr(route, "methods", {"GET"}) - {"HEAD"})
        for prefix in ALIAS_PREFIXES:
            router.add_api_route(
                prefix + suffix,
                route.endpoint,
                methods=methods,
                include_in_schema=False,
            )


_register_aliases()
