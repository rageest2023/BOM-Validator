"""The base class for the answers that agents ask a language model for.

This is pydantic when it is installed. An AI platform's code sandbox may not have it, so a small
stand-in covers the field types that the agents use: text, whole numbers, lists, choices, other
schemas and "or null".
"""

from __future__ import annotations

import types
from enum import Enum
from typing import Any, Union, get_args, get_origin, get_type_hints

try:
    from pydantic import BaseModel, ValidationError
except ImportError:

    class ValidationError(ValueError):
        pass

    class BaseModel:
        def __init__(self, **values: Any):
            fields = get_type_hints(type(self))
            if missing := [f for f in fields if f not in values]:
                raise ValidationError(f"missing: {', '.join(missing)}")
            for name, kind in fields.items():
                setattr(self, name, _convert(values[name], kind, name))

        def __eq__(self, other: object) -> bool:
            return type(self) is type(other) and vars(self) == vars(other)

        def model_dump(self) -> dict[str, Any]:
            def plain(value: Any) -> Any:
                if isinstance(value, list):
                    return [plain(v) for v in value]
                return value.model_dump() if isinstance(value, BaseModel) else value

            return {name: plain(value) for name, value in vars(self).items()}

        @classmethod
        def model_validate(cls, data: Any):
            if not isinstance(data, dict):
                raise ValidationError(f"{cls.__name__} must be a JSON object")
            return cls(**data)

        @classmethod
        def model_json_schema(cls) -> dict[str, Any]:
            return _describe(cls)

    def _convert(value: Any, kind: Any, name: str) -> Any:
        if get_origin(kind) in (Union, types.UnionType):
            if value is None:
                return None
            kind = next(k for k in get_args(kind) if k is not type(None))
        if get_origin(kind) is list:
            if not isinstance(value, list):
                raise ValidationError(f"{name} must be a list")
            return [_convert(v, get_args(kind)[0], name) for v in value]
        if isinstance(value, kind):
            return value
        if issubclass(kind, BaseModel):
            return kind.model_validate(value)
        if issubclass(kind, Enum):
            try:
                return kind(value)
            except ValueError as exc:
                raise ValidationError(f"{name}: {exc}") from exc
        raise ValidationError(f"{name} must be {kind.__name__}")

    def _describe(kind: Any) -> dict[str, Any]:
        if get_origin(kind) in (Union, types.UnionType):
            return {"anyOf": [_describe(k) for k in get_args(kind)]}
        if get_origin(kind) is list:
            return {"type": "array", "items": _describe(get_args(kind)[0])}
        if issubclass(kind, BaseModel):
            fields = {name: _describe(k) for name, k in get_type_hints(kind).items()}
            return {"type": "object", "properties": fields, "required": list(fields)}
        if issubclass(kind, Enum):
            return {"type": "string", "enum": [e.value for e in kind]}
        return {"type": {str: "string", int: "integer", type(None): "null"}[kind]}


def strict_schema(schema: type[BaseModel]) -> dict[str, Any]:
    """The JSON schema of an answer, with no extra fields allowed, as strict modes require."""

    def close(node: Any) -> Any:
        if isinstance(node, list):
            return [close(n) for n in node]
        if not isinstance(node, dict):
            return node
        node = {k: close(v) for k, v in node.items()}
        return {**node, "additionalProperties": False} if node.get("type") == "object" else node

    return close(schema.model_json_schema())


__all__ = ["BaseModel", "ValidationError", "strict_schema"]
