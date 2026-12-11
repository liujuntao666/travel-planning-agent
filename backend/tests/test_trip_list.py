"""我的行程列表：只返回本人行程，删除对话后行程仍可访问。"""

FIRST_MESSAGE = "想去云南玩3天，预算5000元，两个人，休闲一点"
SECOND_MESSAGE = "我从成都出发"


def _auth(user: dict) -> dict:
    return {"Authorization": f"Bearer {user['access_token']}"}


def test_trip_list_isolated_and_survives_conversation_delete(client):
    resp = client.post(
        "/api/v1/users/login", json={"open_id": "wx_trip_list_001", "nickname": "行程列表测试"}
    )
    assert resp.status_code == 200, resp.text
    user = resp.json()
    headers = _auth(user)

    # 新用户初始没有行程
    resp = client.get("/api/v1/trips", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["total"] == 0

    resp = client.post("/api/v1/conversations", json={"user_id": user["id"]}, headers=headers)
    assert resp.status_code == 200, resp.text
    conversation_id = resp.json()["id"]

    for content in (FIRST_MESSAGE, SECOND_MESSAGE):
        resp = client.post(
            f"/api/v1/conversations/{conversation_id}/messages",
            json={"content": content, "start_date": "2026-10-20"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
    trip = body["trip"]
    assert trip is not None

    resp = client.get("/api/v1/trips", headers=headers)
    assert resp.status_code == 200, resp.text
    page = resp.json()
    assert page["total"] == 1
    item = page["items"][0]
    assert item["id"] == trip["id"]
    assert item["conversation_id"] == conversation_id
    assert item["day_count"] == 3
    assert item["start_date"] == "2026-10-20"
    assert item["budget_total"] > 0

    # 删除对话：对话消失，行程保留并解绑
    resp = client.delete(f"/api/v1/conversations/{conversation_id}", headers=headers)
    assert resp.status_code == 200, resp.text

    resp = client.get("/api/v1/trips", headers=headers)
    assert resp.status_code == 200, resp.text
    page = resp.json()
    assert page["total"] == 1
    assert page["items"][0]["conversation_id"] is None

    # 独立行程仍能按 id 打开
    resp = client.get(f"/api/v1/trips/{trip['id']}", headers=headers)
    assert resp.status_code == 200, resp.text
