"""业务路由汇总：批次撤件专用路由先注册，通用资源路由按模块 key 分派。"""
from app.routers import resource, withdrawal

# 顺序敏感：withdrawal 的 /api/withdrawal/... 必须先于 resource 的
# /api/{module}/{entry_id} 动态路由匹配。
ROUTERS = [withdrawal, resource]
