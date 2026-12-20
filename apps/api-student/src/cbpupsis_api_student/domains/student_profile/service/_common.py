"""Internal helpers and audit staging for the student_profile service package."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

from pydantic import EmailStr, TypeAdapter
from pydantic import ValidationError as SchemaValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_student.domains.student_profile.constants import (
    AUDIT_EMAIL_FIELDS,
    AUDIT_PHONE_FIELDS,
    AUDIT_PLAIN_FIELDS,
    EMAIL_SHAPE_PATTERN,
    MANILA_TZ,
    PHILIPPINE_MOBILE_PATTERN,
)
from cbpupsis_shared.domains.audit import client as audit_client

logger = logging.getLogger(__name__)

_EMAIL_ADAPTER = TypeAdapter(EmailStr)


def validate_email(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 255 or not EMAIL_SHAPE_PATTERN.match(cleaned):
        return None
    try:
        return str(_EMAIL_ADAPTER.validate_python(cleaned)).lower()
    except SchemaValidationError:
        return None


def validate_philippine_mobile(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not PHILIPPINE_MOBILE_PATTERN.match(cleaned):
        return None
    return cleaned


def validate_address(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 1000:
        return None
    return cleaned


def mask_for_audit(field: str, value: Any) -> Any:
    """Return ``value`` as the audit trail may hold it (BR-AUTH-007).

    A phone keeps its last 4 digits and an email its first character and domain,
    enough to tell two values apart. Anything not known to be harmless is hidden
    whole, so a new personal field is masked before anyone remembers to list it.
    """
    if value is None:
        return None
    if isinstance(value, dict):
        return {name: mask_for_audit(name, item) for name, item in value.items()}
    if field in AUDIT_PLAIN_FIELDS:
        return value
    text = str(value)
    if field in AUDIT_PHONE_FIELDS and len(text) > 4:
        return "*" * (len(text) - 4) + text[-4:]
    if field in AUDIT_EMAIL_FIELDS and "@" in text:
        local, _, domain = text.rpartition("@")
        return f"{local[:1]}***@{domain}"
    return "***"


def stage_audit_row(
    db: AsyncSession,
    *,
    action: str,
    actor_id: uuid.UUID,
    target_type: str,
    target_id: str,
    field: str,
    prior_value: Any,
    new_value: Any,
    ip_address: str | None,
) -> None:
    """Stage one append-only audit entry in UTC+8 (AC-STU-002.8, BR-AUTH-006).

    Personal data is masked here, so no caller can store it by accident.
    """
    prior_value = mask_for_audit(field, prior_value)
    new_value = mask_for_audit(field, new_value)
    occurred_at = datetime.now(MANILA_TZ)
    audit_client.stage(
        db,
        action=action,
        actor_id=actor_id,
        target_type=target_type,
        target_id=target_id,
        occurred_at=occurred_at,
        prior_state={field: prior_value},
        new_state={field: new_value},
        payload={
            "field": field,
            "prior_value": prior_value,
            "new_value": new_value,
            "actor": str(actor_id),
            "timestamp": occurred_at.isoformat(),
            "ip_address": ip_address,
        },
    )
