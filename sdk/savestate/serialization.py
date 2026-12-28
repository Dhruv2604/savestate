from __future__ import annotations

import dataclasses
import json
from datetime import date, datetime
from typing import Any, Protocol, runtime_checkable


class SerializationError(ValueError):
    """Raised when a durable step input or output cannot be serialized."""


@runtime_checkable
class Serializer(Protocol):
    """Pluggable serializer interface for custom workflow checkpoint payloads."""

    def dumps(self, value: Any) -> str: ...

    def loads(self, raw: str) -> Any: ...


def _default_encoder(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, set):
        return sorted(obj, key=str)
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        # Pydantic v2 compatibility without importing pydantic
        return obj.model_dump()
    if hasattr(obj, "dict") and callable(obj.dict):
        # Pydantic v1 compatibility
        return obj.dict()
    raise TypeError(
        f"Object of type '{type(obj).__name__}' is not JSON-serializable for SaveState checkpoints. "
        "Return JSON-compatible data or pass a custom `serializer` implementing `dumps`/`loads`."
    )


class JsonSerializer:
    """Default safe JSON serializer supporting dicts, lists, dataclasses, dates, and Pydantic models."""

    def __init__(self, *, sort_keys: bool = True, strict: bool = False) -> None:
        self.sort_keys = sort_keys
        self.strict = strict

    def dumps(self, value: Any) -> str:
        try:
            if self.strict:
                return json.dumps(value, sort_keys=self.sort_keys)
            return json.dumps(value, default=_default_encoder, sort_keys=self.sort_keys)
        except (TypeError, ValueError) as exc:
            raise SerializationError(str(exc)) from exc

    def loads(self, raw: str) -> Any:
        try:
            return json.loads(raw)
        except (TypeError, json.JSONDecodeError) as exc:
            raise SerializationError(f"Failed to deserialize checkpoint payload: {exc}") from exc


DEFAULT_SERIALIZER = JsonSerializer()
