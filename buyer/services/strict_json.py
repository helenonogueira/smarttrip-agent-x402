"""Strict JSON decoding for untrusted payment protocol messages."""

import json
import math
from typing import Any, NoReturn


class StrictJSONError(ValueError):
    """Raised when JSON violates strict decoding requirements."""


def _reject_duplicate_keys(
    pairs: list[tuple[str, Any]],
) -> dict[str, Any]:
    """Reject duplicate keys at every JSON object level."""
    result: dict[str, Any] = {}

    for key, value in pairs:
        if key in result:
            raise StrictJSONError("Duplicate JSON object key.")

        result[key] = value

    return result


def _reject_constant(value: str) -> NoReturn:
    """Reject non-standard JSON numeric constants."""
    raise StrictJSONError("Unsupported JSON numeric constant.")


def _parse_finite_float(value: str) -> float:
    """Reject numeric values that overflow into infinity."""
    parsed = float(value)

    if not math.isfinite(parsed):
        raise StrictJSONError("Non-finite JSON numeric value.")

    return parsed


def decode_json_object(raw: str) -> dict[str, Any]:
    """Decode a strict JSON object without ambiguous values."""
    try:
        data = json.loads(
            raw,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
            parse_float=_parse_finite_float,
        )
    except (ValueError, RecursionError) as exc:
        raise StrictJSONError("Invalid strict JSON document.") from exc

    if not isinstance(data, dict):
        raise StrictJSONError("JSON document must contain an object.")

    return data
