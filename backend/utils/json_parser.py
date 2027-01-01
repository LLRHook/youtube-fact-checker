"""Shared utility for parsing JSON from LLM responses."""

import json


_MAX_DEPTH = 128


def _reject_constant(token: str):
    raise ValueError(f"Invalid JSON constant {token}")


def _check(value, depth=0):
    """Reject incomplete Unicode and keep nesting bounded for downstream consumers."""
    if depth >= _MAX_DEPTH:
        raise ValueError("JSON nesting too deep")
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, list):
        for item in value:
            _check(item, depth + 1)
    elif isinstance(value, dict):
        for key, item in value.items():
            key.encode("utf-8")
            _check(item, depth + 1)


def _decode(text):
    try:
        value = json.loads(text, parse_constant=_reject_constant)
        # Most model answers are short and flat. Walk only a possible boundary case.
        if not text.isascii():
            text.encode("utf-8")
        if text.count("[") + text.count("{") >= _MAX_DEPTH or r"\ud" in text or r"\uD" in text:
            _check(value)
        return value
    except json.JSONDecodeError:
        raise  # syntax errors can be surrounding prose
    except (ValueError, RecursionError):
        return None


def parse_llm_json(text: str) -> dict | list | str | int | float | bool | None:
    """Strip markdown fences and parse JSON from an LLM response.

    Returns the parsed object, or None if parsing fails entirely.
    """
    if not isinstance(text, str):
        return None
    text = text.strip()

    # Strip markdown code fences (```json ... ``` or ``` ... ```)
    if text.startswith("```"):
        # Remove opening fence line
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()

    # Try direct parse first
    try:
        return _decode(text)
    except json.JSONDecodeError:
        pass

    # Fallback: extract the outermost JSON structure, preferring whichever starts first
    candidates = []
    for open_ch, close_ch in [("{", "}"), ("[", "]")]:
        start = text.find(open_ch)
        end = text.rfind(close_ch)
        if start != -1 and end > start:
            candidates.append((start, text[start : end + 1]))

    candidates.sort(key=lambda c: c[0])
    for _, fragment in candidates:
        try:
            return _decode(fragment)
        except json.JSONDecodeError:
            continue

    return None
