"""公开只读接口：凭分享令牌查看行程。

该路由不挂任何鉴权依赖，属于登录白名单；令牌由行程所有者生成，
撤销后立即失效，且不返回会话等内部关联字段。
"""
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.db import get_db
from app.common.errors import NotFoundError
from app.itinerary.service import serialize_trip
from app.models import Trip

router = APIRouter(prefix="/public", tags=["public"])


@router.get("/trips/{token}")
def shared_trip(token: str, db: Session = Depends(get_db)) -> dict:
    """按分享令牌返回只读行程，归档、删除或令牌不匹配统一按不存在处理。"""
    if len(token) < 16:
        raise NotFoundError("分享链接已失效")
    trip = db.scalar(
        select(Trip).where(
            Trip.share_token == token,
            Trip.deleted == 0,
            Trip.archived_flag == 0,
        )
    )
    if not trip:
        raise NotFoundError("分享链接已失效")
    data = serialize_trip(db, trip)
    # 公开页不需要会话关联，去掉可减少内部信息暴露
    data.pop("conversation_id", None)
    return data
