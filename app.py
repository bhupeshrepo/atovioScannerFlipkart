import os, sys, io, logging, base64, fitz, subprocess, tempfile, platform, json, urllib.parse
from flask import Flask, render_template, request, jsonify, send_file
from werkzeug.utils import secure_filename

# --------------------------------------------------------------------
# Local modules
# --------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from db import (
    init_db, get_all, upsert_orders,
    assign_product_id, assign_barcode, DB_PATH
)
from parser import parse_labels_from_pdf
from pdf_utils import slice_flipkart_page
from preprocessor import preprocess_and_index  # NEW

PDFTOPRINTER = os.path.join(BASE_DIR, "bin", "PDFtoPrinter.exe")

# --------------------------------------------------------------------
# Flask setup
# --------------------------------------------------------------------
app = Flask(
    __name__,
    static_folder=os.path.join(BASE_DIR, "static"),
    template_folder=os.path.join(BASE_DIR, "templates"),
)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50 MB

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("atovio")

init_db(DB_PATH)

def _json_error(msg, code=400):
    log.error(msg)
    return jsonify({"ok": False, "error": msg}), code

@app.after_request
def nocache(resp):
    try:
        if request.path in ("/data", "/download_csv", "/download_xlsx"):
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            resp.headers["Pragma"] = "no-cache"
    except:
        pass
    return resp

# --------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------
@app.get("/")
def index():
    return render_template("index.html")

# --------------------------------------------------------------------
# Upload → Parse → Upsert → PRE-SLICE all pages (Label + 2×Invoice)
# --------------------------------------------------------------------
@app.post("/upload")
def upload():
    if "file" not in request.files:
        return _json_error("No file provided", 400)
    f = request.files["file"]
    if not f or not f.filename:
        return _json_error("Empty filename", 400)
    if not f.filename.lower().endswith(".pdf"):
        return _json_error("Only PDF files are allowed", 415)
    try:
        safe_name = "uploads_" + secure_filename(os.path.basename(f.filename))
        f.save(safe_name)

        rows = parse_labels_from_pdf(safe_name)
        added = upsert_orders(rows, source_file=os.path.basename(safe_name))

        # NEW: Batch slice the uploaded PDF per page & index the slices for instant printing later
        upload_abs = os.path.join(BASE_DIR, safe_name)
        print_map = preprocess_and_index(upload_abs, rows)

        return jsonify({
            "ok": True,
            "parsed": len(rows),
            "added": added,
            "sliced_pages": len(print_map)
        })
    except Exception as e:
        log.exception("Upload failed")
        return _json_error(f"Failed to process PDF: {e}", 500)

# --------------------------------------------------------------------
@app.get("/data")
def data():
    try:
        return jsonify(get_all())
    except Exception as e:
        return _json_error(f"Failed to read data: {e}", 500)

# --------------------------------------------------------------------
@app.post("/assign")
def assign():
    try:
        payload = request.get_json(force=True)
    except:
        return _json_error("Invalid JSON", 400)

    awb = (payload or {}).get("awb", "").strip()
    pid = (payload or {}).get("product_id", "").strip()
    if not awb or not pid:
        return _json_error("awb and product_id required", 400)

    ok, msg, status = assign_product_id(awb, pid)
    if not ok:
        return _json_error(msg, status)
    return jsonify({"ok": True, "message": msg})

# --------------------------------------------------------------------
# Scan barcode → assign → if group complete → return print_url for pre-sliced PDF
# --------------------------------------------------------------------
@app.post("/assign_barcode")
def assign_barcode_route():
    try:
        payload = request.get_json(force=True)
    except:
        return _json_error("Invalid JSON", 400)

    code    = (payload or {}).get("barcode", "")
    awb     = (payload or {}).get("awb", None)
    printer = (payload or {}).get("printer", "").strip()   # optional

    ok, result, status = assign_barcode(code, awb)
    if not ok:
        return _json_error(result, status)

    # If full order/group is scanned, prepare a print window URL for the sliced PDF
    try:
        if result.get("group_complete") and result.get("source") and result.get("page"):
            src_file = result["source"]          # e.g., uploads_invoice-label-L8YIY3j6P.pdf
            page_idx = int(result["page"])       # page index (1-based) in the original file

            # Look up the pre-sliced file path
            print_map_path = os.path.join(BASE_DIR, "print_map.json")
            sliced_path = ""
            if os.path.exists(print_map_path):
                with open(print_map_path, "r", encoding="utf-8") as f:
                    pm = json.load(f) or {}
                key = f"{src_file}#{page_idx}"
                sliced_path = pm.get(key, "")

            if not sliced_path or not os.path.exists(sliced_path):
                # Fallback: slice on-the-fly (should be rare since we pre-slice at upload)
                src_path = os.path.join(BASE_DIR, src_file)
                tmp_out = tempfile.mktemp(prefix="flipkart_sliced_", suffix=".pdf")
                slice_flipkart_page(src_path, page_idx, tmp_out)
                sliced_path = tmp_out

            q = urllib.parse.quote(sliced_path.replace("\\", "/"))
            result["print_url"] = f"/open_print_window?sliced={q}"

            # Optional silent printing path (kept for backwards-compatibility)
            # If you want to auto-send to a named printer, uncomment:
            # if printer:
            #     if platform.system() == "Windows" and os.path.exists(PDFTOPRINTER):
            #         subprocess.run([PDFTOPRINTER, sliced_path, printer, "/s"], capture_output=True, text=True)
            #     else:
            #         subprocess.run(["lp", "-d", printer, sliced_path], capture_output=True, text=True)

    except Exception as e:
        log.error(f"Auto-print prep error: {e}")

    return jsonify({"ok": True, **result})

# --------------------------------------------------------------------
# Print helpers: open a browser print window for a sliced PDF
# --------------------------------------------------------------------
@app.get("/open_print_window")
def open_print_window():
    path = request.args.get("sliced", "")
    if not path:
        return _json_error("Missing 'sliced' parameter", 400)
    full = os.path.abspath(path)
    if not os.path.exists(full):
        return _json_error("Sliced file not found", 404)

    rel = full.replace("\\", "/")
    html = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Print</title>
<style>html,body{{margin:0;height:100%}} object{{width:100%;height:100%}}</style></head>
<body>
<object data="/serve_pdf?f={urllib.parse.quote(rel)}" type="application/pdf"></object>
<script>window.onload=()=>{{setTimeout(()=>window.print(), 500)}}</script>
</script>
</body></html>"""
    return html, 200, {"Content-Type": "text/html; charset=utf-8"}

@app.get("/serve_pdf")
def serve_pdf():
    p = request.args.get("f", "")
    full = os.path.abspath(p)
    if not (full and os.path.exists(full)):
        return _json_error("File not found", 404)
    return send_file(full, mimetype="application/pdf")

# --------------------------------------------------------------------
# Legacy manual preview route (renders original combined page as image)
# --------------------------------------------------------------------
@app.get("/label_print")
def label_print():
    src = (request.args.get("source") or "").strip()
    page = (request.args.get("page") or "").strip()
    if not src or not src.lower().endswith(".pdf") or not src.startswith("uploads_"):
        return _json_error("Invalid source", 400)
    try:
        page_i = int(page)
        assert page_i >= 1
    except:
        return _json_error("Invalid page", 400)

    pdf_path = os.path.join(BASE_DIR, src)
    if not os.path.exists(pdf_path):
        return _json_error("File not found", 404)

    try:
        doc = fitz.open(pdf_path)
        if page_i > len(doc):
            doc.close()
            return _json_error("Page out of range", 404)
        pix = doc.load_page(page_i - 1).get_pixmap(matrix=fitz.Matrix(3, 3), alpha=False)
        b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")
        doc.close()
        html = f"""<!doctype html><html><head><meta charset="utf-8"><title>Print</title>
<style>html,body{{margin:0}} img{{width:100%}}</style></head>
<body><img src="data:image/png;base64,{b64}"/>
<script>window.onload=()=>{{try{{window.print()}}catch(e){{}}}}</script></body></html>"""
        return html, 200, {"Content-Type": "text/html"}
    except Exception as e:
        return _json_error(f"Render failed: {e}", 500)

# --------------------------------------------------------------------
@app.get("/download_csv")
def download_csv():
    try:
        with open(DB_PATH, "r", encoding="utf-8") as f:
            data = f.read()
        mem = io.BytesIO(data.encode("utf-8")); mem.seek(0)
        return send_file(mem, mimetype="text/csv", as_attachment=True,
                         download_name=os.path.basename(DB_PATH))
    except Exception as e:
        return _json_error(f"Failed to download CSV: {e}", 500)

# --------------------------------------------------------------------
@app.get("/download_xlsx")
def download_xlsx():
    try:
        import openpyxl
        from openpyxl.styles import Font
        from openpyxl.utils import get_column_letter
        rows = get_all()
        wb = openpyxl.Workbook()
        ws = wb.active; ws.title = "orders"
        headers = ["order_date","order_id","customer_name","contact_number","product_name","sku",
                   "quantity","awb","product_id","row_id","created_at","source_file","page_index"]
        ws.append(headers)
        for r in rows: ws.append([r.get(h, "") for h in headers])
        bold = Font(bold=True)
        for c in range(1, len(headers)+1):
            ws.cell(row=1, column=c).font = bold
            ws.column_dimensions[get_column_letter(c)].width = 22
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(rows)+1}"
        mem = io.BytesIO(); wb.save(mem); mem.seek(0)
        return send_file(mem,
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                         as_attachment=True, download_name="orders_db.xlsx")
    except Exception as e:
        return _json_error(f"Failed to generate XLSX: {e}", 500)

# --------------------------------------------------------------------
@app.errorhandler(404)
def not_found(_): return _json_error("Route not found", 404)

@app.errorhandler(500)
def server_error(e):
    log.exception("Server error")
    return _json_error("Internal server error", 500)

# --------------------------------------------------------------------
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=True)
