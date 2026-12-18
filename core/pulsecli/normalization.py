"""Unicode normalization utilities used for stable subject/topic matching."""
from __future__ import annotations

import unicodedata


def normalize_name(value: str) -> str:
    """NFKC-normalize, trim, and casefold a human-readable name.

    The normalized key is for comparisons only; display names are stored as
    entered (apart from outer whitespace). This intentionally makes Unicode
    case variants such as Électro and électro compare equal.
    """
    if not isinstance(value, str):
        raise ValueError("Name must be text.")
    return unicodedata.normalize("NFKC", value).strip().casefold()
