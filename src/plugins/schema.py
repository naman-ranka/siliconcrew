"""Argument models for tools whose definition site is data, not Python.

Every consumer of the registry reads a tool's arguments from a pydantic
``args_schema``: the MCP server advertises ``model_json_schema()``, the Command
Surface validates with ``args_schema(**args)``, and LangChain binds it for the
agent. A command tool (manifest args) or an MCP-proxied tool (a JSON Schema
from the server's lock) therefore needs a real pydantic model too — built here,
once, at load — so plugin tools go through exactly the same validation as the
built-in ones instead of a second, looser path.
"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, create_model

from src.plugins.manifest import IDENTIFIER, ArgSpec

#: Names pydantic reserves on BaseModel; a field with one of these names would
#: shadow a model method. Such a tool is refused rather than silently renamed —
#: a renamed argument is an argument the caller's schema no longer matches.
_RESERVED = frozenset(dir(BaseModel)) | {"model_config"}


class UnsupportedSchema(ValueError):
    """A JSON Schema this module will not translate (and why)."""


def _check_field_name(name: str) -> None:
    if not name.isidentifier() or name.startswith("_") or name in _RESERVED:
        raise UnsupportedSchema(f"argument name {name!r} is not usable as a field name")


def _model_name(tool_name: str) -> str:
    return "".join(p.capitalize() for p in tool_name.split("_") if p) + "Args"


def model_for_command_args(tool_name: str, args: Tuple[ArgSpec, ...]) -> type[BaseModel]:
    """Pydantic model for a command tool's manifest-declared arguments."""
    fields: Dict[str, Any] = {}
    for a in args:
        _check_field_name(a.name)
        if a.type == "files":
            typ: Any = List[str]
        elif a.type == "integer":
            typ = int
        elif a.type == "number":
            typ = float
        elif a.type == "boolean":
            typ = bool
        elif a.type == "enum":
            typ = Literal[tuple(a.choices)]  # type: ignore[valid-type]
        else:
            typ = str
        kwargs: Dict[str, Any] = {"description": a.description or None}
        if a.type == "identifier":
            kwargs["pattern"] = IDENTIFIER.pattern
        if a.min is not None:
            kwargs["ge"] = a.min
        if a.max is not None:
            kwargs["le"] = a.max
        if a.required:
            fields[a.name] = (typ, Field(..., **kwargs))
        else:
            default = a.default
            if default is None and a.type == "boolean":
                default = False
            fields[a.name] = (Optional[typ] if default is None else typ, Field(default, **kwargs))
    return create_model(  # type: ignore[call-overload]
        _model_name(tool_name), __config__=ConfigDict(extra="forbid"), **fields
    )


_JSON_SCALARS = {"string": str, "integer": int, "number": float, "boolean": bool}


def is_nullable(prop: Dict[str, Any]) -> bool:
    """Does this JSON Schema property accept an explicit ``null``?"""
    if not isinstance(prop, dict):
        return False
    t = prop.get("type")
    if t == "null" or (isinstance(t, list) and "null" in t) or prop.get("nullable") is True:
        return True
    if isinstance(prop.get("enum"), list) and None in prop["enum"]:
        return True
    for key in ("anyOf", "oneOf"):
        alts = prop.get(key)
        if isinstance(alts, list) and any(isinstance(a, dict) and a.get("type") == "null" for a in alts):
            return True
    return False


def _json_type(prop: Dict[str, Any]) -> Any:
    if "enum" in prop and isinstance(prop["enum"], list) and prop["enum"] and all(
        isinstance(v, (str, int, float, bool)) for v in prop["enum"]
    ):
        return Literal[tuple(prop["enum"])]  # type: ignore[valid-type]
    t = prop.get("type")
    if isinstance(t, list):
        non_null = [x for x in t if x != "null"]
        t = non_null[0] if len(non_null) == 1 else None
    if t in _JSON_SCALARS:
        return _JSON_SCALARS[t]
    if t == "array":
        items = prop.get("items") if isinstance(prop.get("items"), dict) else {}
        return List[_json_type(items)]  # type: ignore[misc]
    if t == "object":
        return Dict[str, Any]
    return Any


def model_from_json_schema(tool_name: str, schema: Dict[str, Any]) -> type[BaseModel]:
    """Pydantic model for an MCP tool's ``inputSchema``.

    Translates the common subset (scalars, enums, arrays, objects, required,
    defaults, descriptions). Anything richer is typed ``Any`` for that field —
    the server validates its own input, and this model's job is to carry the
    shape and the descriptions to every surface, not to out-validate the
    server that owns the contract.
    """
    if not isinstance(schema, dict):
        raise UnsupportedSchema("inputSchema must be an object")
    if schema.get("type", "object") != "object":
        raise UnsupportedSchema("inputSchema must describe an object")
    props = schema.get("properties") or {}
    if not isinstance(props, dict):
        raise UnsupportedSchema("inputSchema.properties must be a mapping")
    required = set(schema.get("required") or [])
    fields: Dict[str, Any] = {}
    for name, prop in props.items():
        _check_field_name(name)
        prop = prop if isinstance(prop, dict) else {}
        typ = _json_type(prop)
        if is_nullable(prop):
            typ = Optional[typ]   # keep the null branch: a required nullable arg must accept None
        desc = prop.get("description") if isinstance(prop.get("description"), str) else None
        if name in required:
            fields[name] = (typ, Field(..., description=desc))
        else:
            fields[name] = (Optional[typ], Field(prop.get("default"), description=desc))
    extra = "allow" if schema.get("additionalProperties") is True else "forbid"
    return create_model(  # type: ignore[call-overload]
        _model_name(tool_name), __config__=ConfigDict(extra=extra), **fields
    )
