"""Shared helpers for the retailer scrapers."""

import gzip
import json
import os


def save_raw(out_dir, filename, content):
    """Save one raw response, gzip-compressed, never overwriting an existing file.

    content: a str (saved as-is) or a dict/list (saved as JSON).
    """
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, filename + ".gz")
    if os.path.exists(path):
        raise FileExistsError(f"Refusing to overwrite {path}")
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        f.write(text)
    return path
