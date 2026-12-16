"""Keep Garmin's dense time series from flooding the model's context.

A single day of heart-rate data is roughly 720 samples, and a month of Body
Battery is far more. Returning those verbatim wastes context without making the
answer better, so long arrays are downsampled to an evenly spaced subset that
preserves the shape of the series, including its first and last point. Every
reduction is reported back so the model knows the series was thinned and can ask
again with ``full_detail=True``.
"""

from __future__ import annotations

from typing import Any

DEFAULT_MAX_ITEMS = 50


def downsample(items: list[Any], max_items: int) -> list[Any]:
    """Return `max_items` evenly spaced entries, always keeping first and last."""
    if max_items < 1:
        return []
    if len(items) <= max_items:
        return items
    if max_items == 1:
        return [items[0]]
    step = (len(items) - 1) / (max_items - 1)
    indices = sorted({round(i * step) for i in range(max_items)})
    return [items[i] for i in indices]


def compact(
    value: Any,
    *,
    max_items: int = DEFAULT_MAX_ITEMS,
    _path: str = "",
) -> tuple[Any, dict[str, str]]:
    """Recursively thin long arrays, collecting a note for each one reduced."""
    notes: dict[str, str] = {}

    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            child_path = f"{_path}.{key}" if _path else str(key)
            out[key], child_notes = compact(
                item, max_items=max_items, _path=child_path
            )
            notes.update(child_notes)
        return out, notes

    if isinstance(value, list):
        original = len(value)
        items = value
        if original > max_items:
            items = downsample(items, max_items)
            notes[_path or "(root)"] = (
                f"{original} entries downsampled to {len(items)} evenly spaced "
                "samples. Call again with full_detail=true for the whole series."
            )
        out_list: list[Any] = []
        child_path = f"{_path}[]" if _path else "[]"
        for item in items:
            child_value, child_notes = compact(
                item, max_items=max_items, _path=child_path
            )
            out_list.append(child_value)
            notes.update(child_notes)
        return out_list, notes

    return value, notes


def wrap(
    payload: Any,
    *,
    full_detail: bool = False,
    max_items: int = DEFAULT_MAX_ITEMS,
) -> dict[str, Any]:
    """Shape a Garmin payload for return, thinning it unless full detail is asked."""
    if payload is None:
        return {"data": None, "note": "Garmin returned no data for this request."}
    if full_detail:
        return {"data": payload}
    data, notes = compact(payload, max_items=max_items)
    result: dict[str, Any] = {"data": data}
    if notes:
        result["_downsampled"] = notes
    return result
