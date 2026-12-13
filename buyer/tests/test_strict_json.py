"""Security tests for strict JSON decoding."""

from typing import Any

import pytest
from buyer.services.strict_json import (
    StrictJSONError,
    decode_json_object,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("{}", {}),
        ('{"amount":"10000"}', {"amount": "10000"}),
        ('{"success":true}', {"success": True}),
        ('{"value":null}', {"value": None}),
        ('{"value":10}', {"value": 10}),
        ('{"value":10.5}', {"value": 10.5}),
        ('{"value":1e2}', {"value": 100.0}),
        (
            '{"data":{"amount":"10000"}}',
            {"data": {"amount": "10000"}},
        ),
        (
            '{"data":[{"id":"agenda-001"}]}',
            {"data": [{"id": "agenda-001"}]},
        ),
        (
            '{"a":{"value":1},"b":{"value":2}}',
            {"a": {"value": 1}, "b": {"value": 2}},
        ),
    ],
)
def test_valid_json_objects(
    raw: str,
    expected: dict[str, Any],
) -> None:
    assert decode_json_object(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        '{"amount":"10000","amount":"30000"}',
        '{"success":true,"success":false}',
        '{"network":"eip155:84532","network":"eip155:8453"}',
        '{"resource":{"url":"trusted","url":"untrusted"}}',
        '{"accepts":[{"amount":"10000","amount":"30000"}]}',
        '{"data":[{"id":"first","id":"second"}]}',
        '{"amount":"10000","\\u0061mount":"30000"}',
        '{"value":1,"value":1}',
    ],
)
def test_duplicate_keys_are_rejected(raw: str) -> None:
    with pytest.raises(StrictJSONError):
        decode_json_object(raw)


@pytest.mark.parametrize(
    "raw",
    [
        '{"value":NaN}',
        '{"value":Infinity}',
        '{"value":-Infinity}',
        '{"data":{"value":NaN}}',
        '{"data":[Infinity]}',
        '{"value":1e9999}',
        '{"value":-1e9999}',
    ],
)
def test_non_finite_numbers_are_rejected(raw: str) -> None:
    with pytest.raises(StrictJSONError):
        decode_json_object(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        " ",
        "{",
        '{"amount":}',
        '{"amount":"10000",}',
        '{"amount":10000}{"amount":30000}',
        '{"value":01}',
        '{"value":+1}',
        '{"value":undefined}',
        '{"value":nan}',
    ],
)
def test_invalid_json_is_rejected(raw: str) -> None:
    with pytest.raises(StrictJSONError):
        decode_json_object(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "[]",
        "[1,2,3]",
        '"payment"',
        "10000",
        "true",
        "false",
        "null",
    ],
)
def test_non_object_documents_are_rejected(raw: str) -> None:
    with pytest.raises(StrictJSONError):
        decode_json_object(raw)


def test_excessive_nesting_is_rejected() -> None:
    raw = '{"data":' + "[" * 10_000 + "0" + "]" * 10_000 + "}"

    with pytest.raises(StrictJSONError):
        decode_json_object(raw)
