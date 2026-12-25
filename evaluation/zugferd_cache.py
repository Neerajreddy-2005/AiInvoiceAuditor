"""Reads every ZUGFeRD PDF once: page text (the app's own extractor) + the answers in the embedded XML -> JSON."""
import json, re, sys
from multiprocessing import Pool
from pathlib import Path
import pypdfium2
from lxml import etree
from app.extraction import extract_pdf

ROOT = Path("/corpus")
PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)

def find(node, *path):
    """All nodes reached by local names; '//' semantics on the first name only."""
    q = ".//" + "/".join(f"*[local-name()='{p}']" for p in path)
    return node.xpath(q)

def first(node, *paths):
    for p in paths:
        hit = find(node, *p)
        if hit and (hit[0].text or "").strip():
            return hit[0].text.strip()
    return None

def answers(xml):
    r = etree.fromstring(xml, PARSER)
    if "CrossIndustry" not in r.tag:
        return None
    d = first(r, ("ExchangedDocument", "IssueDateTime", "DateTimeString"), ("HeaderExchangedDocument", "IssueDateTime", "DateTimeString"))
    d = re.sub(r"\D", "", d or "")[:8]
    summ = next(iter(find(r, "SpecifiedTradeSettlementHeaderMonetarySummation") +
                     find(r, "SpecifiedTradeSettlementMonetarySummation")), None)
    head = [s for s in find(r, "SpecifiedTradeSettlementHeaderMonetarySummation") + find(r, "SpecifiedTradeSettlementMonetarySummation")
            if find(s, "GrandTotalAmount")]
    summ = head[0] if head else summ
    if summ is None:
        return None
    settle = summ.getparent()
    rates = {x.text for t in settle if etree.QName(t).localname == "ApplicableTradeTax" for x in t
             if etree.QName(x).localname in ("RateApplicablePercent", "ApplicablePercent")}
    lines = []
    for item in find(r, "IncludedSupplyChainTradeLineItem"):
        lt = [x for s in find(item, "SpecifiedTradeSettlementLineMonetarySummation") + find(item, "SpecifiedTradeSettlementMonetarySummation")
              for x in find(s, "LineTotalAmount")]
        if not lt: continue  # comment lines have no amount
        lines.append({"item_code": first(item, ("SpecifiedTradeProduct", "SellerAssignedID")),
            "description": first(item, ("SpecifiedTradeProduct", "Name")), "quantity": first(item, ("BilledQuantity",)),
            "unit_price": first(item, ("NetPriceProductTradePrice", "ChargeAmount")), "line_total": lt[0].text})
    return {"fields": {
        "invoice_number": first(r, ("ExchangedDocument", "ID"), ("HeaderExchangedDocument", "ID")),
        "invoice_date": f"{d[:4]}-{d[4:6]}-{d[6:]}" if len(d) == 8 else None,
        "vendor_name": first(r, ("SellerTradeParty", "Name")),
        "po_number": first(r, ("BuyerOrderReferencedDocument", "IssuerAssignedID"), ("BuyerOrderReferencedDocument", "ID")),
        "currency": first(settle, ("InvoiceCurrencyCode",)),
        "subtotal_amount": first(summ, ("TaxBasisTotalAmount",)), "tax_rate_pct": rates.pop() if len(rates) == 1 else None,
        "tax_amount": first(summ, ("TaxTotalAmount",)), "total_amount": first(summ, ("GrandTotalAmount",))}, "line_items": lines}

def one(path):
    name = path.relative_to(ROOT).as_posix()
    try:
        with pypdfium2.PdfDocument(path) as pdf:
            blobs = [bytes(pdf.get_attachment(i).get_data()) for i in range(pdf.count_attachments())]
        truth = next((a for a in (answers(b) for b in blobs if b.lstrip(b"\xef\xbb\xbf \r\n").startswith(b"<")) if a), None)
        if not truth: return {"file": name, "error": "no answers in the PDF"}
        r = extract_pdf(path)
        return {"file": name, "text": r.text, "method": r.method, "pages": r.pages, **truth}
    except Exception as e:
        return {"file": name, "error": f"{type(e).__name__}: {e}"[:200]}

if __name__ == "__main__":
    files = [p for p in sorted(ROOT.rglob("*.pdf")) if "unstructured" not in p.parts]
    with Pool(8) as pool: rows = list(pool.imap(one, files, chunksize=1))
    good, seen = [], set()
    for r in rows:
        if "error" in r: print("SKIP", r["file"], r["error"]); continue
        if r["text"] in seen: print("DUPLICATE", r["file"]); continue
        seen.add(r["text"]); good.append(r)
    Path(sys.argv[1]).write_text(json.dumps(good, ensure_ascii=False, indent=1), encoding="utf-8")
    print(len(files), "files,", len(good), "usable")
    for r in good: print(r["file"][:95], "|", r["method"], "|", r["fields"]["vendor_name"], "|", len(r["line_items"]))
