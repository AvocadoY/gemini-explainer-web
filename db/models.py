from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Optional
import uuid

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.database import Base

# Assumes this module lives one level below project root (e.g. db/models.py).
PROJECT_ROOT = Path(__file__).resolve().parent.parent
SHARED_DATA_DIR = PROJECT_ROOT / "shared_data"
UPLOADS_DIR = SHARED_DATA_DIR / "uploads"
OUTPUTS_DIR = SHARED_DATA_DIR / "outputs"


class UploadStatus(StrEnum):
    """Lifecycle states of an uploaded presentation."""

    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)

    # ORM cascade handles in-session deletes; DB-level CASCADE is on Upload.user_id.
    uploads: Mapped[list["Upload"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<User(id={self.id!r}, email={self.email!r})>"


class Upload(Base):
    __tablename__ = "uploads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        unique=True,
        nullable=False,
        default=uuid.uuid4,
        index=True,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    upload_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
    )
    finish_time: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=UploadStatus.PENDING.value,
        index=True,
    )
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True, default=None)
    # Nullable to support guest uploads or legacy rows without an owner; SQLite needs PRAGMA foreign_keys=ON.
    user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )

    user: Mapped[Optional["User"]] = relationship(back_populates="uploads")

    @property
    def upload_path(self) -> Path:
        # Fallback to .pptx when the original filename has no extension.
        suffix = Path(self.filename).suffix or ".pptx"
        return UPLOADS_DIR / f"{self.uid}{suffix}"

    @property
    def output_path(self) -> Path:
        return OUTPUTS_DIR / f"{self.uid}.json"

    @property
    def is_done(self) -> bool:
        return self.status == UploadStatus.DONE.value

    def __repr__(self) -> str:
        return f"<Upload(id={self.id!r}, uid={self.uid!r}, status={self.status!r})>"