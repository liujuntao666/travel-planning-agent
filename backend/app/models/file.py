"""用户文件模型：支持分片上传、断点续传与秒传。

文件内容写入磁盘，数据库只保存元数据与已上传分片索引；
分片按偏移写入同一个 .part 文件，因此乱序到达也能正确重组。
"""
from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AuditMixin, Base, PKMixin


class StoredFile(Base, PKMixin, AuditMixin):
    """文件上传会话；file_id 对外暴露，storage_path 仅在服务端使用。"""
    __tablename__ = "t_stored_file"

    file_id: Mapped[str] = mapped_column(String(36), nullable=False, unique=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str | None] = mapped_column(String(128))
    total_size: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_size: Mapped[int] = mapped_column(Integer, nullable=False)
    total_chunks: Mapped[int] = mapped_column(Integer, nullable=False)
    # JSON 数组文本，记录已成功写入的分片下标，用于断点续传
    # MySQL 不允许 TEXT 带默认值，默认值只在 ORM 层给
    uploaded_chunks: Mapped[str] = mapped_column(Text, default="[]")
    status: Mapped[int] = mapped_column(Integer, default=1, server_default="1")  # 1 上传中 2 已完成
    sha256: Mapped[str | None] = mapped_column(String(64))
    storage_path: Mapped[str | None] = mapped_column(String(512))
