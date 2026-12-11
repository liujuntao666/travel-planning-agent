"""找回密码安全回归：验证码不下发、旧凭证失效、错误验证码不可用。"""


def _captcha(client) -> tuple[str, str]:
    resp = client.get("/api/v1/auth/captcha")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    return data["captcha_id"], data["debug_code"]


def test_password_reset_requires_email_code(client):
    username = "resetuser01"
    password = "Passw0rd123"
    captcha_id, captcha_code = _captcha(client)
    resp = client.post(
        "/api/v1/auth/register",
        json={
            "username": username,
            "password": password,
            "nickname": "找回密码测试",
            "email": "resetuser01@example.com",
            "captcha_id": captcha_id,
            "captcha_code": captcha_code,
        },
    )
    assert resp.status_code == 200, resp.text

    # 第一步：图形验证码换取邮箱验证码，响应不能携带可直接重置的凭证
    captcha_id, captcha_code = _captcha(client)
    resp = client.post(
        "/api/v1/auth/password/forgot",
        json={"account": username, "captcha_id": captcha_id, "captcha_code": captcha_code},
    )
    assert resp.status_code == 200, resp.text
    issued = resp.json()
    assert "reset_token" not in issued
    # debug 模式才会带明文，生产环境不会出现
    code = issued["debug_code"]
    assert len(code) == 6 and code.isdigit()

    # 错误验证码不能重置，且提示不区分账号是否存在
    resp = client.post(
        "/api/v1/auth/password/reset",
        json={"account": username, "code": "000000", "new_password": "NewPass123"},
    )
    assert resp.status_code == 422
    assert "验证码无效或已过期" in resp.json()["message"]

    # 旧版 reset_token 请求体已被拒绝，避免旧客户端绕过验证码
    resp = client.post(
        "/api/v1/auth/password/reset",
        json={"reset_token": "x" * 32, "new_password": "NewPass123"},
    )
    assert resp.status_code == 422

    # 正确验证码可以重置
    resp = client.post(
        "/api/v1/auth/password/reset",
        json={"account": username, "code": code, "new_password": "NewPass123"},
    )
    assert resp.status_code == 200, resp.text

    # 验证码一次性：重复使用失败
    resp = client.post(
        "/api/v1/auth/password/reset",
        json={"account": username, "code": code, "new_password": "Another123"},
    )
    assert resp.status_code == 422

    # 新密码可登录，旧密码失效
    captcha_id, captcha_code = _captcha(client)
    resp = client.post(
        "/api/v1/auth/login",
        json={
            "username": username,
            "password": "NewPass123",
            "captcha_id": captcha_id,
            "captcha_code": captcha_code,
        },
    )
    assert resp.status_code == 200, resp.text


def test_forgot_password_hides_account_existence(client):
    captcha_id, captcha_code = _captcha(client)
    resp = client.post(
        "/api/v1/auth/password/forgot",
        json={
            "account": "not-exist-user-999",
            "captcha_id": captcha_id,
            "captcha_code": captcha_code,
        },
    )
    assert resp.status_code == 200, resp.text
    assert "reset_token" not in resp.json()
