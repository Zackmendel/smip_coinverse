"""Typed validation error for pure provider normalization."""


class NormalizationError(ValueError):
    """Raised when a provider payload or record fails validation during normalization."""

    def __init__(self, message: str, *, record_ref: str, field: str) -> None:
        self.record_ref = record_ref
        self.field = field
        super().__init__(f"[{record_ref}] field '{field}': {message}")
