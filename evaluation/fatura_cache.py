"""OCRs the sampled FATURA images with the app's extractor and maps their labels to the reader's fields -> JSON."""
import json, re, sys
from multiprocessing import Pool
from pathlib import Path
from app.extraction import extract_image
from app.parsing import parse_date

def amount(text):
    m = re.search(r"(-?\d[\d,]*\.?\d*)\s*(?:USD|EUR|GBP|INR|[$€£₹])?\s*$", text.strip()); return m and m.group(1).replace(",", "")

def one(p):
    a = json.loads(p.with_suffix(".json").read_text(encoding="utf-8"))
    t = {k: v["text"].strip() for k, v in a.items() if isinstance(v, dict) and v.get("text") and k != "OTHER"}
    tail = lambda k: t[k].split()[-1].lstrip(":#") if k in t else None
    d = parse_date(t["DATE"].split(":", 1)[-1]) if "DATE" in t else None
    taxes = [k for k in t if k.startswith(("TAX", "GST("))]
    tax = t[taxes[0]] if len(taxes) == 1 else None
    rate = re.search(r"\((\d+(?:\.\d+)?)\s*%\)", tax or "")
    cur = re.search(r"USD|EUR|GBP|INR|[$€£₹]", t.get("TOTAL", ""))
    cur = cur and {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR"}.get(cur.group(), cur.group())
    r = extract_image(p)
    return {"file": p.name, "group": p.name.split("_")[0], "text": r.text, "method": r.method, "labels": t, "line_items": [],
            "fields": {"invoice_number": tail("NUMBER"), "invoice_date": d and d.isoformat(), "vendor_name": t.get("SELLER_NAME"),
                       "po_number": tail("PO_NUMBER"), "currency": cur, "subtotal_amount": amount(t.get("SUB_TOTAL", "")),
                       "tax_rate_pct": rate and rate.group(1), "tax_amount": tax and amount(tax), "total_amount": amount(t.get("TOTAL", ""))}}

if __name__ == "__main__":
    with Pool(8) as pool: rows = pool.map(one, sorted(Path("/fatura/sample").glob("*.jpg")), chunksize=2)
    Path(sys.argv[1]).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8"); print(len(rows))
