"""业务路由汇总：移动查验包路由先注册，避免 /api/{module}/{id} 动态路由抢匹配。"""
from app.routers import mobile_pack, resource

ROUTERS = [mobile_pack, resource]
