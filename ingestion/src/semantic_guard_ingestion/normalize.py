"""Normalize source fields without filling in missing product facts."""
import json
import math
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

_PRICE = re.compile(r"^(?:\$\s*)?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,4})?$")


def clean(value: Any) -> Any:
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, dict):
        return {clean(str(key)): clean(item) for key, item in value.items()}
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def json_value(value: Any, default: Any) -> Any:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return default
    return clean(value) if value is not None else default


def identifier(value: Any) -> str:
    return str(value or "").strip().upper()


def price_value(value: Any) -> Decimal | None:
    text = "" if value is None else str(value).strip()
    if not _PRICE.fullmatch(text):
        return None
    try:
        number = Decimal(text.replace("$", "").replace(",", "").strip())
        return number if 0 <= number < Decimal("100000000000000") else None
    except InvalidOperation:
        return None


def bounded_number(value: Any, low: float, high: float) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) and low <= number <= high else None
    except (ValueError, TypeError):
        return None


def nonnegative_int(value: Any) -> int | None:
    try:
        number = int(value)
        return number if 0 <= number <= 9223372036854775807 and str(value).strip() == str(number) else None
    except (ValueError, TypeError, OverflowError):
        return None


def text_value(value: Any) -> str:
    if isinstance(value, list):
        return " ".join(text_value(item) for item in value if item is not None).strip()
    return str(value).strip() if value is not None else ""


# Only parse single, explicit quantities. Ranges and multi-axis dimensions stay in JSON.
_UNITS = {
    "g": ("g", 1), "gram": ("g", 1), "grams": ("g", 1),
    "kg": ("g", 1000), "kilograms": ("g", 1000),
    "oz": ("g", 28.349523125), "ounces": ("g", 28.349523125),
    "lb": ("g", 453.59237), "lbs": ("g", 453.59237), "pounds": ("g", 453.59237),
    "mm": ("mm", 1), "cm": ("mm", 10), "m": ("mm", 1000),
    "in": ("mm", 25.4), "inch": ("mm", 25.4), "inches": ("mm", 25.4),
    "gb": ("GB", 1), "tb": ("GB", 1000), "mb": ("GB", 0.001),
    "mah": ("mAh", 1), "w": ("W", 1), "watts": ("W", 1),
    "hz": ("Hz", 1), "khz": ("Hz", 1000), "mhz": ("Hz", 1000000),
    "ghz": ("Hz", 1000000000),
}
_QUANTITY = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]+)?\s*$")


def numeric_specs(specs: dict) -> list[dict]:
    result = {}
    for key, raw in sorted(specs.items()):
        if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
            continue
        match = _QUANTITY.fullmatch(str(raw))
        if not match:
            continue
        suffix = (match.group(2) or "").lower()
        if suffix and suffix not in _UNITS:
            continue
        unit, scale = _UNITS.get(suffix, ("number", 1))
        value = float(match.group(1)) * scale
        name = re.sub(r"[^a-z0-9]+", "_", str(key).lower()).strip("_")
        if name and math.isfinite(value):
            result.setdefault(name, dict(name=name, value=value, unit=unit))
    return list(result.values())


def product(row: dict, category: str) -> dict:
    row = clean(row)
    raw = json_value(row.get("source_record_json"), {})
    if not isinstance(raw, dict):
        raw = {}
    pid = identifier(row.get("product_id") or row.get("parent_asin"))
    if not pid:
        raise ValueError("Product has no canonical identifier")
    path = raw.get("categories") or row.get("categories") or []
    if not isinstance(path, list):
        path = []
    specs = json_value(row.get("details_json"), {})
    if not isinstance(specs, dict):
        specs = {}
    brand = text_value(row.get("brand")) or None
    title = text_value(row.get("title")) or None
    description = text_value(row.get("description")) or None
    features = row.get("features") or []
    identifier_keys = {"sku", "model", "model number", "item model number", "manufacturer part number"}
    extra_ids = [value for key, value in specs.items()
                 if str(key).lower().replace("_", " ").strip() in identifier_keys
                 and isinstance(value, (str, int)) and not isinstance(value, bool)
                 and 0 < len(str(value).strip()) <= 128]
    ids = sorted({identifier(v) for v in (pid, row.get("product_id"), row.get("asin"), *extra_ids)
                  if identifier(v)})
    # Keep source values intact separately. Bound only the text sent to search/models.
    context = " | ".join(part for part in [
        brand, text_value(path) or category.replace("_", " "), title,
        text_value(specs_to_text(specs))[:3000], text_value(features)[:4000],
        (description or "")[:7000],
    ] if part)[:16000]
    return dict(product_id=pid, title=title, brand=brand, category=category,
                category_path=path, description=description, features=features,
                price=price_value(row.get("price")), currency=None,
                availability=text_value(raw.get("availability")) or None,
                specifications=specs, numeric_attributes=numeric_specs(specs), identifiers=ids, contextual_text=context,
                source_record=raw, average_rating=bounded_number(row.get("average_rating"), 0, 5),
                rating_count=nonnegative_int(row.get("rating_count")))


def specs_to_text(specs: dict) -> str:
    return " | ".join(f"{key}: {text_value(value)}" for key, value in sorted(specs.items())
                      if value is not None)


def review(row: dict) -> dict:
    row = clean(row)
    pid = identifier(row.get("parent_asin"))
    rid = text_value(row.get("review_id"))
    if not pid or not rid:
        raise ValueError("Review has no product or review identifier")
    rating = bounded_number(row.get("rating"), 1, 5)
    stamp = row.get("timestamp")
    try:
        created = datetime.fromtimestamp(int(stamp) / 1000, timezone.utc) if stamp is not None else None
    except (ValueError, TypeError, OverflowError, OSError):
        created = None
    raw = json_value(row.get("source_record_json"), {})
    return dict(product_id=pid, review_id=rid, title=text_value(row.get("title")) or None,
                review_text=text_value(row.get("text")), rating=rating,
                verified_purchase=row.get("verified_purchase"), created_at=created,
                helpful_vote=nonnegative_int(row.get("helpful_vote")),
                source_record=raw if isinstance(raw, dict) else {})
