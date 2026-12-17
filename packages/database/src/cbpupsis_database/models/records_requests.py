"""SQLAlchemy models owned by the records requests domain (US-FORM-005)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Index, LargeBinary, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from cbpupsis_database.base import Base, UUIDMixin

REQUEST_TYPE_MAX_LENGTH = 30
STATE_MAX_LENGTH = 30
PURPOSE_MAX_LENGTH = 500
REMARKS_MAX_LENGTH = 2000
VERIFICATION_CODE_MAX_LENGTH = 64
VERIFICATION_CODE_HASH_LENGTH = 64


class RecordsRequest(UUIDMixin, Base):
    """Student request for an official transcript or honorable dismissal."""

    __tablename__ = "records_requests"

    student_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    request_type: Mapped[str] = mapped_column(String(REQUEST_TYPE_MAX_LENGTH))
    purpose: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(
        String(STATE_MAX_LENGTH),
        default="PENDING_CLEARANCE",
        server_default="PENDING_CLEARANCE",
    )
    remarks: Mapped[str | None] = mapped_column(Text, default=None)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None)
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    issued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    verification_code: Mapped[str | None] = mapped_column(
        String(VERIFICATION_CODE_MAX_LENGTH), default=None
    )
    verification_code_hash: Mapped[str | None] = mapped_column(
        String(VERIFICATION_CODE_HASH_LENGTH), unique=True, default=None
    )
    document_pdf: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("ix_records_requests_student_id_created", "student_id", "created_at"),
        Index("ix_records_requests_state", "state"),
    )
