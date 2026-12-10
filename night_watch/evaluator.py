"""Strict rule AST evaluator for Night Watch."""

from __future__ import annotations

import unicodedata
from typing import Any, Callable, Optional, Set


class _MissingSentinel:
    """Sentinel representing a missing or null fact value."""

    def __repr__(self) -> str:
        return "MISSING"


MISSING = _MissingSentinel()


def json_type_tag(val: Any) -> Optional[str]:
    """Return strict JSON scalar type tag ('bool', 'int', 'str') or None."""
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, int):
        return "int"
    if isinstance(val, str):
        return "str"
    return None


def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(fact_val: Any, op: str, expected: Any) -> bool:
    """Evaluate a single leaf condition according to Rule Language §1.4."""
    if op == "is_missing":
        return fact_val is MISSING or fact_val is None

    if fact_val is MISSING or fact_val is None:
        return False

    fact_tag = json_type_tag(fact_val)
    if fact_tag is None:
        return False

    if op in ("eq", "neq"):
        exp_tag = json_type_tag(expected)
        if exp_tag != fact_tag:
            return False
        return (fact_val == expected) if op == "eq" else (fact_val != expected)

    if op in ("gt", "gte", "lt", "lte"):
        if fact_tag != "int" or json_type_tag(expected) != "int":
            return False
        if op == "gt":
            return fact_val > expected
        if op == "gte":
            return fact_val >= expected
        if op == "lt":
            return fact_val < expected
        return fact_val <= expected

    if op in ("in", "not_in"):
        if not isinstance(expected, list):
            return False
        matched = False
        for elem in expected:
            if json_type_tag(elem) == fact_tag and elem == fact_val:
                matched = True
                break
        return matched if op == "in" else (not matched)

    if op == "contains_any":
        if fact_tag != "str" or not isinstance(expected, list):
            return False
        if not expected:
            return False
        haystack = _nfc_lower(fact_val)
        for elem in expected:
            if not isinstance(elem, str):
                continue
            if _nfc_lower(elem) in haystack:
                return True
        return False

    return False


def eval_condition(node: dict[str, Any], lookup_fn: Callable[[str], Any]) -> bool:
    """Recursively evaluate a compiled condition AST."""
    if "all" in node:
        return all(eval_condition(child, lookup_fn) for child in node["all"])
    if "any" in node:
        return any(eval_condition(child, lookup_fn) for child in node["any"])
    if "not" in node:
        return not eval_condition(node["not"], lookup_fn)
    if "fact" in node:
        fact_val = lookup_fn(node["fact"])
        return eval_leaf(fact_val, node["op"], node.get("value"))
    return False


def collect_referenced_facts(node: dict[str, Any], out: Optional[Set[str]] = None) -> Set[str]:
    """Collect all fact/feature names referenced in a condition AST."""
    if out is None:
        out = set()
    if "all" in node:
        for child in node["all"]:
            collect_referenced_facts(child, out)
    elif "any" in node:
        for child in node["any"]:
            collect_referenced_facts(child, out)
    elif "not" in node:
        collect_referenced_facts(node["not"], out)
    elif "fact" in node:
        out.add(node["fact"])
    return out
