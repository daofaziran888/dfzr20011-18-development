"""移动查验包服务的命名兼容模块：某些调用方按 inspection_pack 命名导入。"""
from app.services.mobile_pack import (
    KIND_PHOTO,
    KIND_RECEIPT,
    KIND_RECTIFY,
    MobilePackService,
    MobilePackError,
    canonical_json,
    sha256_hex,
)

InspectionPackService = MobilePackService

__all__ = [
    "MobilePackService",
    "InspectionPackService",
    "MobilePackError",
    "canonical_json",
    "sha256_hex",
    "KIND_RECTIFY",
    "KIND_RECEIPT",
    "KIND_PHOTO",
]
