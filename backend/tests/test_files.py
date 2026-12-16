"""文件分片上传、断点续传、秒传与 Range 下载测试。"""
import hashlib


def _headers(user: dict) -> dict:
    return {"Authorization": f"Bearer {user['access_token']}"}


def test_chunk_upload_resume_range_download(client, user):
    content = b"hello world"
    sha = hashlib.sha256(content).hexdigest()
    init = client.post(
        "/api/v1/files",
        json={
            "filename": "demo.txt",
            "total_size": len(content),
            "chunk_size": 4,
            "content_type": "text/plain",
            "sha256": sha,
        },
        headers=_headers(user),
    )
    assert init.status_code == 200, init.text
    body = init.json()
    file_id = body["file_id"]
    assert body["total_chunks"] == 3
    assert body["missing_chunks"] == [0, 1, 2]

    # 乱序上传：先传最后一片，再传第一片
    for index, chunk in ((2, content[8:]), (0, content[:4])):
        resp = client.put(
            f"/api/v1/files/{file_id}/chunks/{index}",
            content=chunk,
            headers=_headers(user),
        )
        assert resp.status_code == 200, resp.text
    meta = client.get(f"/api/v1/files/{file_id}", headers=_headers(user)).json()
    assert meta["uploaded_chunks"] == [0, 2]
    assert meta["missing_chunks"] == [1]

    # 模拟页面刷新后按 sha256 续传：返回同一个 file_id
    resume = client.post(
        "/api/v1/files",
        json={"filename": "demo.txt", "total_size": len(content), "sha256": sha},
        headers=_headers(user),
    ).json()
    assert resume["file_id"] == file_id
    assert resume["uploaded_chunks"] == [0, 2]

    resp = client.put(
        f"/api/v1/files/{file_id}/chunks/1", content=content[4:8], headers=_headers(user)
    )
    assert resp.status_code == 200, resp.text
    resp = client.post(
        f"/api/v1/files/{file_id}/complete", json={"sha256": sha}, headers=_headers(user)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == 2

    # Range 下载：只取第 3-6 字节
    resp = client.get(
        f"/api/v1/files/{file_id}/download",
        headers={**_headers(user), "Range": "bytes=3-6"},
    )
    assert resp.status_code == 206, resp.text
    assert resp.content == content[3:7]
    assert resp.headers["content-range"] == f"bytes 3-6/{len(content)}"

    full = client.get(f"/api/v1/files/{file_id}/download", headers=_headers(user))
    assert full.status_code == 200
    assert full.content == content

    # 秒传：相同 sha256 再次初始化直接返回已完成文件
    again = client.post(
        "/api/v1/files",
        json={"filename": "copy.txt", "total_size": len(content), "sha256": sha},
        headers=_headers(user),
    ).json()
    assert again["instant"] is True
    assert again["completed"] is True
    assert again["file_id"] == file_id
