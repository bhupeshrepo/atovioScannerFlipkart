"""
pdf_utils.py
Utility to slice a Flipkart combined Label+Invoice page
into:
  • Page-1 → Shipping Label (zoomed to 70×30 mm)
  • Page-2 → Invoice (rotated 90°)
  • Page-3 → Invoice copy (rotated 90°)
"""

import fitz   # PyMuPDF


def slice_flipkart_page(src_pdf: str, page_num: int, out_pdf: str):
    """
    src_pdf  : path to original uploaded PDF
    page_num : 1-based page number in src_pdf
    out_pdf  : output file path for the new 3-page sliced PDF
    """

    doc = fitz.open(src_pdf)
    if page_num < 1 or page_num > len(doc):
        raise ValueError(f"Page {page_num} out of range")

    pg = doc.load_page(page_num - 1)
    full = pg.rect

    # -------------------------------------------------
    # DEFINE CROP REGIONS
    # -------------------------------------------------
    # ⚠️ Adjust these Y-coordinates after inspecting
    #     a real Flipkart PDF page.
    #
    # Example assumption:
    #   - Top ~0-280 pt is label area
    #   - Below 280 pt is invoice area
    #
    label_top    = 0
    label_bottom = 280            #  <<< tune this after visual check

    r_label   = fitz.Rect(full.x0, label_top,    full.x1, label_bottom)
    r_invoice = fitz.Rect(full.x0, label_bottom, full.x1, full.y1)

    # -------------------------------------------------
    # CREATE OUTPUT PDF
    # -------------------------------------------------
    out = fitz.open()

    # Page-1: label in fixed 70×30 mm canvas
    W = 70 / 25.4 * 72     # 70 mm → pt
    H = 30 / 25.4 * 72     # 30 mm → pt
    p1 = out.new_page(width=W, height=H)
    p1.show_pdf_page(p1.rect, doc, page_num - 1, clip=r_label)

    # Page-2 & 3: invoice rotated 90°
    inv_w = r_invoice.height     # after rotation → width = height
    inv_h = r_invoice.width
    for _ in range(2):
        p = out.new_page(width=inv_w, height=inv_h)
        p.show_pdf_page(p.rect, doc, page_num - 1, clip=r_invoice, rotate=90)

    out.save(out_pdf)
    out.close()
    doc.close()
