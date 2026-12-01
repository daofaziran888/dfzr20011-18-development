"""证据包服务的命名兼容模块：移动查验包即本案证据文件包。"""
from app.services.mobile_pack import MobilePackService, MobilePackError

EvidencePackService = MobilePackService

__all__ = ["MobilePackService", "EvidencePackService", "MobilePackError"]
