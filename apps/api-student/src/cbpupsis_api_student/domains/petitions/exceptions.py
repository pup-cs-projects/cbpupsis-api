"""Errors for the petitions list."""

from __future__ import annotations

from cbpupsis_core.exceptions import AppError


class InvalidPetitionQueryError(AppError):
    status_code = 400
    code = "INVALID_INPUT"

    def __init__(self, detail: str, *, field: str, allowed=None) -> None:
        fields: dict[str, object] = {"field": field}
        if allowed is not None:
            fields["allowed"] = list(allowed)
        super().__init__(detail, response_fields=fields)
