"""字典维护、操作审计、敏感字段加密与上传类型校验的接口测试。"""
import pytest

from app.api.files import _check_filename, _check_magic
from app.common.config import settings
from app.common.crypto import blind_index, decrypt, encrypt
from app.common.db import SessionLocal
from app.common.errors import ValidationError
from app.models import OperationLog


def _headers(user: dict) -> dict:
    return {"Authorization": f"Bearer {user['access_token']}"}


def _admin_headers(client) -> dict:
    """用种子管理员登录；后台接口都要求 Bearer 令牌。"""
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


def test_crypto_roundtrip_and_legacy_passthrough():
    """密文可解回明文；历史明文不报错；盲索引大小写与空格不敏感。"""
    cipher = encrypt("13800138000")
    assert cipher.startswith("enc:v1:")
    assert "13800138000" not in cipher
    assert decrypt(cipher) == "13800138000"
    # 老数据是明文，解密函数必须原样返回，否则升级后老用户无法找回密码
    assert decrypt("legacy@example.com") == "legacy@example.com"
    assert blind_index("A@B.com", "email") == blind_index(" a@b.com ", "email")
    # 同一明文两次加密结果不同（随机 nonce），但盲索引一致
    assert encrypt("13800138000") != cipher


def test_style_crud_writes_operation_log(client):
    """新增/修改/删除风格，并能在操作日志里查到对应痕迹。"""
    headers = _admin_headers(client)
    payload = {
        "style_code": "TD_TEST", "style_name": "测试风格", "min_poi_per_day": 1,
        "max_poi_per_day": 2, "pace": "适中", "drive_limit_km": 100,
        "nap_required": 0, "description": "用例创建", "status": 1,
    }
    created = client.post("/api/v1/admin/styles", json=payload, headers=headers)
    assert created.status_code == 200, created.text
    style_id = created.json()["id"]

    listed = client.get("/api/v1/admin/styles", params={"keyword": "TD_TEST"}, headers=headers)
    assert listed.status_code == 200
    assert any(item["id"] == style_id for item in listed.json()["items"])

    updated = client.patch(
        f"/api/v1/admin/styles/{style_id}",
        json={"style_name": "测试风格改", "max_poi_per_day": 3},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["style_name"] == "测试风格改"

    logs = client.get("/api/v1/admin/operations", params={"module": "dict"}, headers=headers)
    assert logs.status_code == 200
    body = logs.json()
    assert body["total"] >= 2
    actions = {item["action"] for item in body["items"]}
    assert {"CREATE", "UPDATE"} <= actions
    # 变更前的快照要能还原出旧名称，这是「用日志恢复数据」的依据
    update_log = next(
        item for item in body["items"]
        if item["action"] == "UPDATE" and item["target_id"] == str(style_id)
    )
    assert "测试风格" in (update_log["before_json"] or "")

    deleted = client.delete(f"/api/v1/admin/styles/{style_id}", headers=headers)
    assert deleted.status_code == 200
    again = client.get("/api/v1/admin/styles", params={"keyword": "TD_TEST"}, headers=headers)
    assert all(item["id"] != style_id for item in again.json()["items"])


def test_dictionary_requires_permission(client, user):
    """普通用户访问字典与操作日志应被拒绝，说明权限码确实生效。"""
    assert client.get("/api/v1/admin/styles", headers=_headers(user)).status_code == 403
    assert client.get("/api/v1/admin/tags", headers=_headers(user)).status_code == 403
    assert client.get("/api/v1/admin/operations", headers=_headers(user)).status_code == 403


def test_style_duplicate_code_conflict(client):
    """编码重复要返回 409，而不是写进去两条。"""
    headers = _admin_headers(client)
    payload = {"style_code": "TD_DUP", "style_name": "重复风格"}
    assert client.post("/api/v1/admin/styles", json=payload, headers=headers).status_code == 200
    assert client.post("/api/v1/admin/styles", json=payload, headers=headers).status_code == 409


def test_operation_log_persisted_with_operator(client):
    """审计记录必须落库并带上操作人，供后台列表检索。"""
    with SessionLocal() as db:
        rows = db.query(OperationLog).filter(OperationLog.module == "dict").all()
        assert rows
        assert all(row.operator_name for row in rows)


def test_upload_filename_and_magic_check(tmp_path):
    """扩展名白名单与文件头校验：改后缀的伪装文件会被拒绝。"""
    assert _check_filename("行程单.pdf") == ".pdf"
    with pytest.raises(ValidationError):
        _check_filename("payload.exe")

    fake = tmp_path / "fake.png"
    fake.write_bytes(b"MZ\x90\x00 not a png")  # Windows 可执行文件头
    with pytest.raises(ValidationError):
        _check_magic(fake, ".png")

    real = tmp_path / "real.png"
    real.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    _check_magic(real, ".png")  # 合法文件不抛异常
