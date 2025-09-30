# preprocessor.py
import os, json
from typing import Dict, List
from pdf_utils import slice_flipkart_page  # uses PyMuPDF fitz
# (We already built pdf_utils.py earlier)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PRINT_MAP_PATH = os.path.join(BASE_DIR, "print_map.json")

def _best_id(row: Dict[str, str], page_index: int) -> str:
    """Choose a stable filename for the sliced PDF."""
    oid = (row.get("order_id") or "").strip()
    if oid:
        return oid
    awb = (row.get("awb") or "").strip()
    if awb:
        return awb
    return f"page-{page_index:03d}"

def preprocess_and_index(upload_pdf: str, parsed_rows: List[Dict]) -> Dict[str, str]:
    """
    For each unique page_index in parsed_rows:
      - slice that page into: label (70x30mm), invoice (rotated), invoice copy (rotated)
      - write to sliced/<order_id or awb>.pdf
      - store a mapping:  "<source_file>#<page_index>" -> "sliced/<filename>.pdf"
    """
    out_dir = os.path.join(BASE_DIR, "sliced")
    os.makedirs(out_dir, exist_ok=True)

    # Load/merge with existing map to avoid re-slicing older uploads
    if os.path.exists(PRINT_MAP_PATH):
        with open(PRINT_MAP_PATH, "r", encoding="utf-8") as f:
            print_map = json.load(f) or {}
    else:
        print_map = {}

    # group rows by page_index (one sliced PDF per original page)
    by_page: Dict[int, List[Dict]] = {}
    for r in parsed_rows:
        try:
            p = int(r.get("page_index") or 0)
        except Exception:
            p = 0
        if p <= 0:
            continue
        by_page.setdefault(p, []).append(r)

    src_key_prefix = os.path.basename(upload_pdf)

    for page_idx, rows in by_page.items():
        # pick a stable name based on first row on that page
        ident = _best_id(rows[0], page_idx)
        out_path = os.path.join(out_dir, f"{ident}.pdf")

        # Only slice if we haven't already for this upload#page combination
        map_key = f"{src_key_prefix}#{page_idx}"
        if map_key in print_map and os.path.exists(print_map[map_key]):
            continue

        slice_flipkart_page(upload_pdf, page_idx, out_path)
        print_map[map_key] = out_path.replace("\\", "/")

    # Save the merged map
    with open(PRINT_MAP_PATH, "w", encoding="utf-8") as f:
        json.dump(print_map, f, indent=2)

    return print_map
