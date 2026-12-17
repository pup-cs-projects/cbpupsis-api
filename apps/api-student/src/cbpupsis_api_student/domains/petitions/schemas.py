"""The one item shape every kind of request is listed in."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class PetitionDTO(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class PetitionItem(PetitionDTO):
    """One filed request. No reviewer name or id, by design (AC-FORM-003.3)."""

    id: uuid.UUID
    kind: str
    subject: str
    filed_at: datetime
    status: str
    step: str | None = None
    decided_at: datetime | None = None
    remarks: str | None = None


class PetitionPage(PetitionDTO):
    items: list[PetitionItem]
    total: int
    limit: int
    offset: int
