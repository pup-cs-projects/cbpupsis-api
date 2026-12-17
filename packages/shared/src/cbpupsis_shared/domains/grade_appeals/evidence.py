"""Content inspection for grade appeal evidence (SRS 4.2).

The file name and the declared MIME type are ignored: only the bytes decide
whether the upload is a PDF, JPEG, or PNG. The same structural checks as the
Correction of Entry grading sheet, with the 5 MB appeal limit.
"""

from __future__ import annotations

import warnings
from io import BytesIO

from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from cbpupsis_shared.domains.grade_appeals.constants import MAX_EVIDENCE_BYTES
from cbpupsis_shared.domains.grade_appeals.exceptions import (
    EvidenceTooLargeError,
    UnsupportedEvidenceError,
)


def check_evidence_size(content: bytes) -> None:
    """Refuse an empty file or one over the 5 MB limit before parsing it."""
    if len(content) > MAX_EVIDENCE_BYTES:
        raise EvidenceTooLargeError
    if not content:
        raise UnsupportedEvidenceError


def inspect_evidence(content: bytes) -> str:
    """Return the content type the bytes prove, or raise."""
    check_evidence_size(content)
    try:
        if content.startswith(b"%PDF-"):
            reader = PdfReader(BytesIO(content), strict=True)
            if reader.is_encrypted or not len(reader.pages):
                raise UnsupportedEvidenceError
            return "application/pdf"
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content)) as picture:
                if picture.format not in {"PNG", "JPEG"}:
                    raise UnsupportedEvidenceError
                kind = picture.format
                picture.verify()
            with Image.open(BytesIO(content)) as picture:
                picture.load()
        return "image/png" if kind == "PNG" else "image/jpeg"
    except (
        PdfReadError,
        UnidentifiedImageError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        SyntaxError,
        EOFError,
        IndexError,
        OverflowError,
        RecursionError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise UnsupportedEvidenceError from exc
