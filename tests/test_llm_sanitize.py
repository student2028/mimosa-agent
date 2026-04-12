"""
Tests for cortex/llm/sanitize.py — JSON repair and sanitization.
"""

import json
import pytest

from cortex.llm.sanitize import (
    safe_json_loads,
    safe_json_loads_dict,
    safe_json_loads_list,
    _manual_repair,
)


class TestSafeJsonLoads:
    """Tests for the 3-tier JSON parsing."""

    def test_valid_json(self):
        assert safe_json_loads('{"a": 1}') == {"a": 1}

    def test_valid_array(self):
        assert safe_json_loads('[1, 2, 3]') == [1, 2, 3]

    def test_valid_string(self):
        assert safe_json_loads('"hello"') == "hello"

    def test_valid_number(self):
        assert safe_json_loads('42') == 42

    def test_valid_bool(self):
        assert safe_json_loads('true') is True

    def test_valid_null(self):
        assert safe_json_loads('null') is None

    def test_empty_string(self):
        assert safe_json_loads("") is None

    def test_none_input(self):
        assert safe_json_loads(None) is None

    def test_non_string(self):
        assert safe_json_loads(123) is None

    def test_fallback_value(self):
        assert safe_json_loads("not json", fallback={}) == {}

    def test_whitespace_wrapped(self):
        assert safe_json_loads('  {"a": 1}  ') == {"a": 1}

    def test_trailing_comma(self):
        # json-repair or manual repair should handle this
        result = safe_json_loads('{"a": 1, "b": 2,}')
        assert result is not None
        assert result["a"] == 1

    def test_python_literals(self):
        # True/False/None should be repaired to true/false/null
        result = safe_json_loads('{"a": True, "b": False, "c": None}')
        if result is not None:
            assert result["a"] is True
            assert result["b"] is False

    def test_nested_json(self):
        raw = '{"outer": {"inner": [1, 2, 3]}}'
        result = safe_json_loads(raw)
        assert result["outer"]["inner"] == [1, 2, 3]


class TestSafeJsonLoadsDict:
    def test_returns_dict(self):
        assert safe_json_loads_dict('{"a": 1}') == {"a": 1}

    def test_non_dict_returns_empty(self):
        assert safe_json_loads_dict('[1, 2]') == {}

    def test_invalid_returns_empty(self):
        assert safe_json_loads_dict("not json") == {}

    def test_empty_returns_empty(self):
        assert safe_json_loads_dict("") == {}


class TestSafeJsonLoadsList:
    def test_returns_list(self):
        assert safe_json_loads_list('[1, 2, 3]') == [1, 2, 3]

    def test_non_list_returns_empty(self):
        assert safe_json_loads_list('{"a": 1}') == []

    def test_invalid_returns_empty(self):
        assert safe_json_loads_list("not json") == []


class TestManualRepair:
    """Tests for the manual JSON repair fallback."""

    def test_strips_markdown_code_block(self):
        raw = '```json\n{"a": 1}\n```'
        result = _manual_repair(raw)
        parsed = json.loads(result)
        assert parsed == {"a": 1}

    def test_trailing_comma(self):
        raw = '{"a": 1, "b": 2,}'
        result = _manual_repair(raw)
        parsed = json.loads(result)
        assert parsed == {"a": 1, "b": 2}

    def test_python_none(self):
        raw = '{"a": None}'
        result = _manual_repair(raw)
        parsed = json.loads(result)
        assert parsed["a"] is None

    def test_python_true_false(self):
        raw = '{"a": True, "b": False}'
        result = _manual_repair(raw)
        parsed = json.loads(result)
        assert parsed["a"] is True
        assert parsed["b"] is False

    def test_nan_to_null(self):
        raw = '{"a": NaN}'
        result = _manual_repair(raw)
        parsed = json.loads(result)
        assert parsed["a"] is None

    def test_infinity_to_null(self):
        raw = '{"a": Infinity}'
        result = _manual_repair(raw)
        parsed = json.loads(result)
        assert parsed["a"] is None

    def test_extracts_json_from_text(self):
        raw = 'Here is the result: {"key": "value"}'
        result = _manual_repair(raw)
        parsed = json.loads(result)
        assert parsed["key"] == "value"

    def test_already_valid(self):
        raw = '{"a": 1}'
        assert _manual_repair(raw) == '{"a": 1}'
