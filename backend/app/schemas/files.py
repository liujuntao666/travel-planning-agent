"""文件上传请求模型：初始化与完成校验。"""
from pydantic import BaseModel, Field


class FileInitIn(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    total_size: int = Field(ge=1)
    chunk_size: int | None = Field(default=None, ge=1, le=5 * 1024 * 1024)
    content_type: str | None = Field(default=None, max_length=128)
    # 可选 sha256：用于秒传与断点续传；不传则只能按本次 file_id 续传
    sha256: str | None = Field(default=None, min_length=64, max_length=64, pattern="^[a-fA-F0-9]{64}$")


class FileCompleteIn(BaseModel):
    sha256: str | None = Field(default=None, min_length=64, max_length=64, pattern="^[a-fA-F0-9]{64}$")
