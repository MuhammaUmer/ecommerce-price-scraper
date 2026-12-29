import json
import math
from pathlib import Path
import re

import pandas as pd

PREFERRED_COLUMN_ORDER = [
    "product_id",
    "product_name",
    "product_url",
    "handle",
    "brand",
    "category",
    "description",
    "price",
    "compare_at_price",
    "price_min",
    "price_max",
    "currency",
    "sku",
    "availability",
    "variant_count",
    "variants",
    "images",
    "tags",
    "options",
    "platform",
    "source",
    "source_url",
    "scraped_at",
    "name",
    "website",
    "email",
    "phone",
    "address",
    "business_url",
    "validation_status",
    "validation_errors",
]

ILLEGAL_EXCEL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def sanitize_filename(filename, expected_ext):
    stem = Path(str(filename).strip() or "export").name
    if stem.lower().endswith(f".{expected_ext.lower()}"):
        stem = stem[: -(len(expected_ext) + 1)]
    safe_stem = re.sub(r'[<>:"/\\|?*]+', "_", stem).strip(" .") or "export"
    return f"{safe_stem}.{expected_ext}"


def format_cell_value(value):
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, list):
        if not value:
            return ""
        if all(not isinstance(item, (dict, list)) for item in value):
            text = " | ".join(str(item) for item in value if item is not None)
        else:
            text = json.dumps(value, ensure_ascii=False)
        return ILLEGAL_EXCEL_CHARS_RE.sub("", text)
    if isinstance(value, dict):
        if not value:
            return ""
        text = json.dumps(value, ensure_ascii=False)
        return ILLEGAL_EXCEL_CHARS_RE.sub("", text)

    text = str(value)
    return ILLEGAL_EXCEL_CHARS_RE.sub("", text)


def prepare_export_dataframe(records):
    if not records:
        raise ValueError("Cannot export an empty dataset.")

    all_keys = []
    seen = set()
    for rec in records:
        if isinstance(rec, dict):
            for key in rec.keys():
                if key not in seen:
                    seen.add(key)
                    all_keys.append(key)

    ordered_cols = [col for col in PREFERRED_COLUMN_ORDER if col in seen]
    for col in all_keys:
        if col not in ordered_cols:
            ordered_cols.append(col)

    rows = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        row = {col: format_cell_value(rec.get(col)) for col in ordered_cols}
        rows.append(row)

    return pd.DataFrame(rows, columns=ordered_cols)
