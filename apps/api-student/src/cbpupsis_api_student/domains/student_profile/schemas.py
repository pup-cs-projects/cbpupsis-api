"""Pydantic schemas (DTOs) for the student_profile domain (US-STU-002)."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field, StrictBool


class StudentProfileUpdate(BaseModel):
    """The contact fields a student may change. Send at least one.

    Any other name is 422 VALIDATION_ERROR, and a locked field is 403
    PROFILE_FIELD_LOCKED; both name the field.
    """

    model_config = ConfigDict(extra="forbid")

    phone: str | None = Field(default=None, description="+639XXXXXXXXX or 09XXXXXXXXX.")
    emailAddress: str | None = None
    permanentAddress: str | None = None
    currentAddress: str | None = None


class EmergencyContactCreate(BaseModel):
    """A new emergency contact. Email and address are optional."""

    model_config = ConfigDict(extra="forbid")

    name: str
    relationship: str
    phone: str = Field(description="+639XXXXXXXXX or 09XXXXXXXXX.")
    email: str | None = None
    address: str | None = None
    isPrimary: StrictBool = False


class EmergencyContactUpdate(BaseModel):
    """Changes to an emergency contact. Send at least one field.

    A null email or address clears it.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    relationship: str | None = None
    phone: str | None = Field(default=None, description="+639XXXXXXXXX or 09XXXXXXXXX.")
    email: str | None = None
    address: str | None = None
    isPrimary: StrictBool | None = None


class ProfileFieldEntry(BaseModel):
    """One profile field with its value and self-service editability flag."""

    value: str | int | None
    editable: bool


class EmergencyContactSummaryRead(BaseModel):
    """Minimised emergency contact shown on the main profile read (BR-AUTH-007).

    Deliberately omits ``address`` and ``email``: those are served only on the
    dedicated emergency-contact edit endpoints.
    """

    id: uuid.UUID
    name: str
    relationship: str
    phone: str
    isPrimary: bool


class EmergencyContactDetailRead(BaseModel):
    """Full emergency contact returned on the dedicated contact edit endpoints."""

    id: uuid.UUID
    name: str
    relationship: str
    phone: str
    email: str | None = None
    address: str | None = None
    isPrimary: bool
    message: str | None = None


class StudentProfileRead(BaseModel):
    """Student profile response with per-field editability and minimised contacts."""

    studentId: str
    avatarUrl: str | None = None
    petitionRoute: str
    fields: dict[str, ProfileFieldEntry]
    emergencyContacts: list[EmergencyContactSummaryRead]
    message: str | None = None


class AvatarUploadRead(BaseModel):
    """Confirmation returned when a student uploads a valid profile picture."""

    avatarUrl: str
    url: str
    contentType: str
    sizeBytes: int
    message: str = "Profile picture uploaded successfully."
