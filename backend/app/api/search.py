"""全文搜索接口：资源聚合搜索、索引重建与状态查询。

搜索是增强能力：ES 不可用时 service 会自动降级为数据库 LIKE，接口始终返回 200，
并用 backend/degraded/degraded 字段告诉调用方当前数据来源。
"""
# ══════════════════════════════════════════════════════════════════
# 全文检索接口
# GET  /search          关键词 + 类型 + 分页；ES 优先，异常自动降级 DB
# GET  /search/status   当前搜索后端、索引文档数
# POST /search/reindex  手动全量重建索引（管理员/运营权限）
# 权限：路由级 resource:read；搜索行为写入 t_user_event。
# ══════════════════════════════════════════════════════════════════
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.common.auth import get_current_user
from app.common.db import get_db
from app.common.rbac import require_permission
from app.models import User
from app.profile.service import record_event
from app.search import service

router = APIRouter(
    prefix="/search",
    tags=["search"],
    # 接口权限在路由层统一声明，等价 @PreAuthorize
    dependencies=[Depends(require_permission("resource:read"))],
)


@router.get("")
def search(
    keyword: str = Query(..., min_length=1, max_length=64, description="搜索关键词"),
    resource_type: str | None = Query(
        None,
        alias="type",
        pattern="^(poi|hotel|restaurant|tips)$",
        description="资源类型：poi / hotel / restaurant / tips，不传为全部",
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """全文搜索景点/酒店/餐饮/锦囊；中文按 2~4 字 ngram 匹配。"""
    result = service.search_resources(keyword, resource_type, page, page_size)
    # 搜索行为入库，供用户画像和推荐使用
    # 搜索行为入库供画像/推荐使用；结果本身来自 ES，不影响搜索延迟
    record_event(db, current.id, "search", "resource", None)
    db.commit()
    return result


@router.get("/status")
def status() -> dict:
    """返回当前搜索后端与索引文档数，供前端展示「ES / 数据库兜底」。"""
    return service.search_status()


@router.post(
    "/reindex",
    dependencies=[Depends(require_permission("system:log:read"))],
)
def reindex() -> dict:
    """手动重建 ES 索引（管理员/运营权限）。"""
    # 手动重建走全量 _bulk；与启动重建共用同一个 service 入口
    return service.refresh_search_index()
