"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.patrol_route import PatrolRouteService
from app.services.water_sample import WaterSampleService
from app.services.bankline import BanklineService
from app.services.species import SpeciesService
from app.services.weather import WeatherService
from app.services.photo import PhotoService
from app.services.pollution import PollutionService
from app.services.device import DeviceService
from app.services.offline_sync import OfflineSyncService
from app.services.dispatch import DispatchService
from app.services.report import ReportService
from app.services.rectify import RectifyService
from app.services.season_report import SeasonReportService
from app.services.baseline import BaselineService
from app.services.warning import WarningService
from app.services.vehicle import VehicleService
from app.services.meeting import MeetingService
from app.services.marker import MarkerService
from app.services.case_receipt import CaseReceiptService
from app.services.inspection_todo import InspectionTodoService
from app.services.mobile_pack import MobilePackService

mobile_pack_service = MobilePackService()

SERVICES: dict[str, BaseModuleService] = {
    "patrol_route": PatrolRouteService(),
    "water_sample": WaterSampleService(),
    "bankline": BanklineService(),
    "species": SpeciesService(),
    "weather": WeatherService(),
    "photo": PhotoService(),
    "pollution": PollutionService(),
    "device": DeviceService(),
    "offline_sync": OfflineSyncService(),
    "dispatch": DispatchService(),
    "report": ReportService(),
    "rectify": RectifyService(),
    "season_report": SeasonReportService(),
    "baseline": BaselineService(),
    "warning": WarningService(),
    "vehicle": VehicleService(),
    "meeting": MeetingService(),
    "marker": MarkerService(),
    "case_receipt": CaseReceiptService(),
    "inspection_todo": InspectionTodoService(),
    "mobile_pack": mobile_pack_service,
    # 命名别名：移动查验包 / 查验包 / 证据包
    "inspection_pack": mobile_pack_service,
    "evidence_pack": mobile_pack_service,
}


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module)
