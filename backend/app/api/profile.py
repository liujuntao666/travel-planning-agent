"""个人画像接口：仅本人可读、可刷新、可清除自己的标签。

全部接口都要求 Bearer 令牌，用户 id 一律取自当前会话，不接受外部传入，
因此不存在越权读他人画像的入口；刷新接口额外做了按用户限流。
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.common.auth import get_current_user
from app.common.db import get_db
from app.common.ratelimit import enforce
from app.models import User
from app.profile.service import clear_user_tags, list_user_tags, refresh_user_tags

router = APIRouter(prefix="/profile", tags=["profile"])


@router.get("/tags")
def my_tags(
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """读取当前用户的画像标签，只读不重建缓存。"""
    items = list_user_tags(db, current.id)
    return {"items": items, "total": len(items)}


@router.post("/tags/refresh")
def refresh_tags(
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """根据行为事件重新计算画像标签；按用户限流，避免频繁重算拖垮数据库。"""
    enforce(f"profile:tags:{current.id}", 5, 300, "刷新过于频繁，请稍后再试")
    items = refresh_user_tags(db, current.id)
    db.commit()
    return {"message": "标签已刷新", "items": items, "total": len(items)}


@router.delete("/tags")
def clear_tags(
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """清空当前用户的全部画像标签，返回实际删除数量。"""
    removed = clear_user_tags(db, current.id)
    db.commit()
    return {"message": f"已清除 {removed} 个标签", "removed": removed}
