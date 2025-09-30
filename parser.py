# parser.py — Flipkart-first, JSON-driven SKU parser
from __future__ import annotations
import json, os, re
from datetime import datetime
from typing import List, Dict, Any
import fitz  # PyMuPDF

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SKU_JSON_PATH = os.path.join(BASE_DIR, "sku_map.json")

# ---------- load SKU map ----------
def _load_sku_map() -> Dict[str, str]:
    """
    Load case-insensitive SKU->name map from sku_map.json.
    Fallback to sane defaults if file missing.
    """
    default_map = {
        "AT0001": "atovio pebble black",
        "AT0002": "atovio pebble blue",
        "AT0003": "atovio pebble white",
        "AT0004": "atovio pebble pink",
        "AT0020": "Round Neck Strap",
        "AT0021": "Silver Metallic Chain",
        "AT0022": "Black Metallic Chain",
    }
    path = SKU_JSON_PATH
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f) or {}
            # normalize keys to uppercase, values to str
            m = {str(k).upper().strip(): str(v).strip() for k, v in raw.items()}
            # keep defaults for any missing keys
            default_map.update(m)
        except Exception:
            pass
    return default_map

SKU_MAP = _load_sku_map()
SKU_KEYS = sorted(SKU_MAP.keys(), key=len, reverse=True)  # longest first to avoid partial collisions

# ---------- helpers ----------
def _norm_date(s: str) -> str:
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%d-%m-%Y")
        except ValueError:
            pass
    # also handle Flipkart style "24-09-2025, 09:12 AM"
    m = re.search(r"(\d{2}-\d{2}-\d{4})", s)
    return m.group(1) if m else s

def _find_first(regex: re.Pattern, text: str) -> str:
    m = regex.search(text)
    return (m.group(1).strip() if m else "")

def _qty_from_cess(lines: List[str]) -> int | None:
    """
    Fallback qty detector:
      - find a line that contains 'CESS:' (e.g., 'IGST: 18.00% | CESS: 0.00%  1')
      - return the last integer token on that line
      - if not found, look ahead 2 lines for a standalone integer
    """
    for i, raw in enumerate(lines):
        ln = (raw or "").strip()
        if "CESS" in ln.upper():
            # integers on same line
            ints = re.findall(r"\b(\d+)\b", ln)
            if ints:
                try:
                    return int(ints[-1])
                except Exception:
                    pass
            # lookahead up to 2 lines
            for j in (i+1, i+2):
                if j < len(lines):
                    ints2 = re.findall(r"\b(\d+)\b", (lines[j] or ""))
                    if ints2:
                        try:
                            return int(ints2[-1])
                        except Exception:
                            pass
    return None

# ---------- page parser ----------
ORDER_ID_RX   = re.compile(r"Order\s*Id\s*:\s*([A-Z0-9]+)", re.IGNORECASE)
ORDER_DATE_RX = re.compile(r"Order\s*Date\s*:\s*([0-9]{2}-[0-9]{2}-[0-9]{4}[^,\n]*)", re.IGNORECASE)
AWB_RX        = re.compile(r"AWB\s*No\.?\s*([A-Z0-9]+)", re.IGNORECASE)
NAME_RX       = re.compile(r"^Name:\s*(.+?)(?:,|$)", re.IGNORECASE)

def _parse_flipkart_page(lines: List[str], page_idx: int) -> List[Dict[str, Any]]:
    # join once for easy regex, but also keep lines
    blob = "\n".join(lines)
    blob_up = blob.upper()

    # 1) SKU detection — strictly from your JSON map (case-insensitive)
    found_sku = ""
    for sku_key in SKU_KEYS:
        if sku_key in blob_up:
            found_sku = sku_key
            break
    if not found_sku:
        # No mapped SKU → drop this page
        return []

    product_name = SKU_MAP.get(found_sku, "").strip()

    # 2) Quantity — TOTAL QTY first, else CESS fallback, else 1
    q = 1
    m = re.search(r"TOTAL\s+QTY\s*:\s*(\d+)", blob, re.IGNORECASE)
    if m:
        try: q = int(m.group(1))
        except: pass
    else:
        alt = _qty_from_cess(lines)
        if isinstance(alt, int) and alt > 0:
            q = alt

    # 3) Order fields
    order_id   = _find_first(ORDER_ID_RX, blob)
    order_date = _norm_date(_find_first(ORDER_DATE_RX, blob))
    awb        = _find_first(AWB_RX, blob)

    customer_name = ""
    for ln in lines:
        m = NAME_RX.search((ln or "").strip())
        if m:
            customer_name = m.group(1).strip()
            break

    return [{
        "order_date": order_date,
        "order_id": order_id,
        "customer_name": customer_name,
        "contact_number": "",   # not on Flipkart label
        "product_name": product_name,
        "sku": found_sku,
        "quantity": q,
        "awb": awb,
        "product_id": "",
        "page_index": page_idx,
    }]

# ---------- public entry ----------
def parse_labels_from_pdf(pdf_path: str) -> List[Dict[str, Any]]:
    """
    Parse each page independently:
      • If page contains any SKU from sku_map.json -> return exactly ONE row for that page
      • Else → skip the page (return nothing for it)
    This behavior matches your requirement to drop non-matching pages.
    """
    doc = fitz.open(pdf_path)
    rows: List[Dict[str, Any]] = []
    for p in range(len(doc)):
        t = doc.load_page(p).get_text("text")
        lines = [(ln or "").strip() for ln in t.splitlines()]
        page_rows = _parse_flipkart_page(lines, p + 1)
        rows.extend(page_rows)
    doc.close()
    return rows
