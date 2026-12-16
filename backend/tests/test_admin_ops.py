"""运营配置、工具日志、行程生命周期与权限边界的接口测试。"""
from datetime import date, timedelta
from uuid import uuid4

from app.common.config import settings
from app.common.db import SessionLocal
from app.models import Trip, User


def _headers(user: dict) -> dict:
    return {"Authorization": f"Bearer {user['access_token']}"}


def _admin_headers(client) -> dict:
    captcha = client.get("/api/v1/auth/captcha").json()
    resp = client.post(
        "/api/v1/auth/login",
        json={
            "username": settings.seed_admin_username,
            "password": settings.seed_admin_password,
            "captcha_id": captcha["captcha_id"],
            "captcha_code": captcha["debug_code"],
        },
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _create_trip(client, user: dict, start_date: str = "2026-10-20") -> dict:
    resp = client.post(
        "/api/v1/conversations", json={"user_id": user["id"]}, headers=_headers(user)
    )
    assert resp.status_code == 200, resp.text
    conversation_id = resp.json()["id"]
    resp = client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "我从成都出发，想去大理玩3天2晚，预算3000元", "start_date": start_date},
        headers=_headers(user),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["trip"], body
    return body["trip"]


def test_admin_overview_and_tool_log_permission(client, user):
    headers = _admin_headers(client)
    resp = client.get("/api/v1/admin/overview", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert {
        "trips", "archived_trips", "conversations", "exports",
        "tool_calls", "tool_degraded", "tool_degrade_rate", "active_users_30d",
    } <= set(body)
    trend = client.get("/api/v1/admin/trend?days=7", headers=headers).json()
    assert len(trend["items"]) == 7
    assert trend["items"][-1]["date"] >= trend["items"][0]["date"]

    # 普通用户缺少 system:log:read，不能看工具日志与运营总览
    resp = client.get("/api/v1/tool-logs", headers=_headers(user))
    assert resp.status_code == 403, resp.text
    resp = client.get("/api/v1/admin/overview", headers=_headers(user))
    assert resp.status_code == 403, resp.text

    resp = client.get("/api/v1/tool-logs", headers=headers)
    assert resp.status_code == 200, resp.text


def test_ops_route_and_persona_crud(client):
    headers = _admin_headers(client)
    code = f"R-{uuid4().hex[:8]}"
    resp = client.post(
        "/api/v1/ops/routes",
        json={"route_code": code, "title": "测试线路", "city": "大理", "day_count": 3},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    route_id = resp.json()["id"]

    resp = client.patch(
        f"/api/v1/ops/routes/{route_id}", json={"title": "测试线路（改）"}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["title"] == "测试线路（改）"

    resp = client.get("/api/v1/ops/routes", params={"keyword": code}, headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["total"] == 1

    resp = client.delete(f"/api/v1/ops/routes/{route_id}", headers=headers)
    assert resp.status_code == 200, resp.text

    pcode = f"P-{uuid4().hex[:8]}"
    resp = client.post(
        "/api/v1/ops/personas",
        json={"persona_code": pcode, "persona_name": "测试风格", "tone": "亲切"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    persona_id = resp.json()["id"]
    resp = client.patch(
        f"/api/v1/ops/personas/{persona_id}", json={"tone": "专业"}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["tone"] == "专业"
    resp = client.delete(f"/api/v1/ops/personas/{persona_id}", headers=headers)
    assert resp.status_code == 200, resp.text


def test_trip_archive_resume_and_delete(client, user):
    trip = _create_trip(client, user)
    trip_id = trip["id"]
    lifecycle_status = trip["status"]

    # 生命周期状态可单独过滤（新行程为 2=已生成）
    filtered = client.get(
        "/api/v1/trips", params={"status": lifecycle_status}, headers=_headers(user)
    ).json()
    assert any(item["id"] == trip_id for item in filtered["items"])

    # 归档不覆盖 status，只改 archived_flag
    resp = client.patch(
        f"/api/v1/trips/{trip_id}", json={"archived": True}, headers=_headers(user)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["archived_flag"] == 1
    assert resp.json()["status"] == lifecycle_status
    archived = client.get(
        "/api/v1/trips", params={"archived": True}, headers=_headers(user)
    ).json()
    assert any(item["id"] == trip_id for item in archived["items"])
    resp = client.post(f"/api/v1/trips/{trip_id}/resume", headers=_headers(user))
    assert resp.status_code == 422, resp.text

    # 恢复后归档标记清除，status 保持不变，可以继续续聊
    resp = client.patch(
        f"/api/v1/trips/{trip_id}", json={"archived": False}, headers=_headers(user)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["archived_flag"] == 0
    assert resp.json()["status"] == lifecycle_status
    resp = client.post(f"/api/v1/trips/{trip_id}/resume", headers=_headers(user))
    assert resp.status_code == 200, resp.text
    conversation_id = resp.json()["conversation_id"]
    resp = client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "加一天", "start_date": "2026-10-20"},
        headers=_headers(user),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["intent"] == "ADJUST"
    assert resp.json()["trip"]["trip"]["day_count"] == trip["trip"]["day_count"] + 1

    # 删除后详情不可见
    resp = client.delete(f"/api/v1/trips/{trip_id}", headers=_headers(user))
    assert resp.status_code == 200, resp.text
    resp = client.get(f"/api/v1/trips/{trip_id}", headers=_headers(user))
    assert resp.status_code == 404, resp.text


def test_trip_share_public_access(client, user):
    trip = _create_trip(client, user)
    trip_id = trip["id"]

    resp = client.post(f"/api/v1/trips/{trip_id}/share", headers=_headers(user))
    assert resp.status_code == 200, resp.text
    token = resp.json()["share_token"]
    assert resp.json()["share_path"] == f"/?share={token}"

    # 公开接口不需要 Authorization，且不暴露会话关联字段
    resp = client.get(f"/api/v1/public/trips/{token}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["trip"]["title"] == trip["trip"]["title"]
    assert "conversation_id" not in body

    # 撤销后旧令牌立即失效
    resp = client.delete(f"/api/v1/trips/{trip_id}/share", headers=_headers(user))
    assert resp.status_code == 200, resp.text
    resp = client.get(f"/api/v1/public/trips/{token}")
    assert resp.status_code == 404, resp.text

    # 归档行程不允许分享
    client.patch(f"/api/v1/trips/{trip_id}", json={"archived": True}, headers=_headers(user))
    resp = client.post(f"/api/v1/trips/{trip_id}/share", headers=_headers(user))
    assert resp.status_code == 422, resp.text


def test_trip_reminder_job_is_idempotent(client, user, monkeypatch):
    from app.common import scheduler

    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    trip = _create_trip(client, user, start_date=tomorrow)
    trip_id = trip["id"]
    # 窗口外的行程不应提前收到提醒
    far_trip = _create_trip(
        client, user, start_date=(date.today() + timedelta(days=3)).isoformat()
    )
    db = SessionLocal()
    try:
        owner = db.get(User, user["id"])
        owner.email = "traveler@example.com"
        db.commit()
    finally:
        db.close()

    # SMTP 未配置时不投递、不写标记
    monkeypatch.setattr(scheduler, "smtp_ready", lambda: False)
    scheduler._send_trip_reminders_daily()
    db = SessionLocal()
    try:
        assert db.get(Trip, trip_id).reminder_sent_at is None
    finally:
        db.close()

    # 模拟投递成功后写入标记，再次执行不会重复发送
    sent: list[int] = []
    monkeypatch.setattr(scheduler, "smtp_ready", lambda: True)
    monkeypatch.setattr(
        scheduler, "send_trip_reminder",
        lambda *args, **kwargs: sent.append(1) or True,
    )
    scheduler._send_trip_reminders_daily()
    scheduler._send_trip_reminders_daily()
    db = SessionLocal()
    try:
        assert db.get(Trip, trip_id).reminder_sent_at is not None
        assert db.get(Trip, far_trip["id"]).reminder_sent_at is None
        assert len(sent) == 1
    finally:
        db.close()


def test_trip_ownership_and_export_content(client, user):
    trip = _create_trip(client, user)
    trip_id = trip["id"]

    other = client.post(
        "/api/v1/users/login", json={"open_id": "wx_test_other", "nickname": "其他用户"}
    ).json()
    # 他人不能读取不属于自己的行程
    resp = client.get(f"/api/v1/trips/{trip_id}", headers=_headers(other))
    assert resp.status_code == 403, resp.text

    # 公众号长文导出内容应包含行程标题，且文件名可访问
    resp = client.post(
        f"/api/v1/trips/{trip_id}/exports",
        json={"format": "WECHAT_ARTICLE"},
        headers=_headers(user),
    )
    assert resp.status_code == 200, resp.text
    export = resp.json()
    assert export["status"] == 2, export.get("fail_reason")
    html_resp = client.get(export["file_url"])
    assert html_resp.status_code == 200
    assert trip["trip"]["title"] in html_resp.text

    # 触发标签重算，至少应产出时长/风格类标签
    resp = client.post("/api/v1/profile/tags/refresh", headers=_headers(user))
    assert resp.status_code == 200, resp.text
    codes = {item["tag_code"] for item in resp.json()["items"]}
    assert any(code.startswith("LENGTH_") for code in codes)
    assert any(code.startswith("STYLE_") for code in codes)
