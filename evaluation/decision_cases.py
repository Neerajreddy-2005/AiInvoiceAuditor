"""Makes invoices with known answers, to measure the decision (approve, review or reject), not only the reading.

    python evaluation/decision_cases.py <output folder>        needs: pip install playwright, playwright install chromium

Every company and transaction is invented. Each invoice is either right, so it should be approved, or has one
planted problem, so it must not be. The layouts (labels, column order, dates, money, style) are drawn at random
from ordinary invoice wording, without looking at the reader's word lists. "dev" is for tuning; "holdout" uses
other layouts and is scored once.
"""
import html
import json
import random
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from playwright.sync_api import sync_playwright

LAYOUTS = {"dev": range(1, 7), "holdout": range(7, 19)}
CORRECT, WRONG = 8, 12  # invoices per layout
CENT = Decimal("0.01")

# problem -> the checks that should notice it, as check_type/field_name
PROBLEMS = {
    "price_over": ["erp_price/unit_price"], "price_extreme": ["erp_price/unit_price"],
    "quantity_over": ["erp_quantity/quantity"], "extra_line": ["erp_line/line_item"],
    "line_billed_twice": ["erp_line/line_item"], "item_swapped": ["erp_line/line_item", "erp_line/item_code"],
    "line_total_wrong": ["arithmetic/line_total"], "subtotal_wrong": ["arithmetic/subtotal_amount"],
    "tax_amount_wrong": ["arithmetic/tax_amount"], "total_wrong": ["arithmetic/total_amount"],
    "hidden_fee": ["arithmetic/total_amount"], "tax_rate_wrong": ["erp_tax/tax_rate_pct"],
    "currency_wrong": ["erp_currency/currency"], "po_unknown": ["erp_po/po_number"], "po_missing": ["erp_po/po_number"],
    "vendor_wrong": ["erp_vendor/vendor_name"], "duplicate": ["duplicate/invoice_number"],
    "order_billed_again": ["duplicate/po_number"],
}

ITEMS = {
    "office": ["Ergonomic keyboard", "Whiteboard, magnetic 120 x 90 cm", "Stapler, heavy duty", "A4 copier paper, 5 reams",
               "Desk lamp LED", "Filing cabinet 3 drawer", "Ballpoint pens, box of 50", "Footrest, adjustable"],
    "tools": ["Torque wrench 1/2 inch", "Hex key set 9 piece", "Safety helmet white", "Extension cable 25 m",
              "Cordless drill 18V", "Spirit level 60 cm", "Work gloves size 10", "Tool bag, canvas"],
    "it": ["USB-C docking station", "27 inch monitor", "Wireless mouse", "HDMI cable 2 m", "External SSD 1 TB",
           "Laptop sleeve 14 inch", "Webcam 1080p", "8-port network switch"],
    "food": ["Mineral water 24 x 500 ml", "Coffee beans 1 kg", "Paper cups, sleeve of 100", "Fruit basket, large",
             "Tea assortment 80 bags", "Biscuits, catering tin", "Oat milk 6 x 1 l", "Napkins, pack of 250"],
    "services": ["Consulting day, senior", "Site inspection", "Boiler maintenance visit", "Translation, per page",
                 "Graphic design hours", "Fire extinguisher service", "Data entry hours", "Courier delivery"],
}
FIRST = ["Aldbury", "Brightwell", "Corvane", "Dunmore", "Eastfield", "Fairholt", "Glenrock", "Hartley", "Ivybridge", "Kestrel",
         "Larkspur", "Merrow", "Norcliffe", "Oakhurst", "Penrose", "Quarry Bank", "Redfern", "Silverdale", "Tamworth", "Westbrook"]
TRADE = {"office": "Office Products", "tools": "Industrial Supply", "it": "Technology", "food": "Provisions", "services": "Services"}
SUFFIX = ["Ltd", "Limited", "Inc.", "LLC", "PLC", "Corp"]
STREETS = ["Mill Road", "Station Street", "Park Avenue", "Harbour Way", "King Street", "Industrial Estate"]
CITIES = ["Leeds LS1 4AP", "Austin, TX 78701", "Dublin D02 X285", "Portland, OR 97204", "Bristol BS1 5TR", "Cork T12 W8K2"]

LABELS = {
    "title": ["INVOICE", "Invoice", "Tax Invoice", "Sales Invoice"],
    "number": ["Invoice No", "Invoice Number", "Invoice #", "Inv. No.", "Invoice No.", "Document No.", "Invoice ID"],
    "date": ["Invoice Date", "Date", "Date of issue", "Issue Date", "Issued", "Billing Date"],
    "po": ["PO Number", "Purchase Order", "P.O. No.", "Your Order No.", "PO #", "Order Reference", "Customer PO"],
    "buyer": ["Bill To", "Billed to", "Customer", "Sold To", "Invoice to"],
    "code": ["Item Code", "SKU", "Product Code", "Part No.", "Item No.", "Ref"],
    "text": ["Description", "Item", "Product", "Details", "Item Description"],
    "qty": ["Qty", "Quantity", "Units", "QTY"],
    "price": ["Unit Price", "Price", "Rate", "Unit Cost", "Price each"],
    "total": ["Amount", "Total", "Line Total", "Net Amount", "Total Price"],
    "net": ["Subtotal", "Sub Total", "Net Total", "Net Amount", "Total excl. tax", "Amount before tax"],
    "tax": ["VAT", "Tax", "Sales Tax", "GST"],
    "gross": ["Total", "Total Due", "Grand Total", "Amount Due", "Balance Due", "Invoice Total", "Total Payable"],
}
ORDERS = [["code", "text", "qty", "price", "total"], ["text", "qty", "price", "total"], ["code", "text", "price", "qty", "total"],
          ["qty", "code", "text", "price", "total"], ["text", "price", "qty", "total"], ["pos", "code", "text", "qty", "price", "total"]]
DATES = ["%d %B %Y", "%B %d, %Y", "%d-%b-%Y", "%Y-%m-%d", "%d %b %Y"]
FONTS = ["Arial", "Georgia", "Verdana", "Calibri", "'Times New Roman'", "Tahoma", "'Trebuchet MS'"]
SYMBOL = {"GBP": "£", "USD": "$", "EUR": "€"}


def layout(number):
    r = random.Random(f"layout-{number}")
    return {**{k: r.choice(v) for k, v in LABELS.items()}, "columns": r.choice(ORDERS), "date_format": r.choice(DATES),
            "font": r.choice(FONTS), "size": r.choice(["9.5pt", "10.5pt", "11pt"]), "colon": r.choice([":", ":", ""]),
            "money": r.choice(["symbol", "symbol", "code before", "code once"]), "details": r.choice(["lines", "table", "stacked"]),
            "lines": r.choice(["grid", "rules", "none"]), "accent": r.choice(["#1f3a5f", "#7a2e1d", "#22543d", "#222"]),
            "rate": r.choice(["{tax} ({rate}%)", "{tax} {rate}%", "{tax} @ {rate}%"]), "reverse": r.random() < 0.4}


def make_order(r, number):
    trade = r.choice(list(ITEMS))
    style = r.choice(["{a}-{n}", "{a}{n}", "{n}"])
    lines = []
    for i, text in enumerate(r.sample(ITEMS[trade], r.randint(2, 5)), 1):
        code = style.format(a=trade[:3].upper(), n=r.randint(1000, 99999))
        lines.append({"line_number": i, "item_code": code, "description": text, "quantity": str(r.choice([1, 2, 3, 5, 8, 10, 12, 24, 40, 100])),
                      "unit_price": str(Decimal(r.randint(150, 45000)) / 100)})
    return {"number": f"{r.choice(['PO-', 'PO', '45'])}{number}{r.randint(10, 99)}", "trade": trade, "currency": r.choice(["GBP", "USD", "EUR"]),
            "vendor": f"{r.choice(FIRST)} {TRADE[trade]} {r.choice(SUFFIX)}", "rate": r.choice(["20", "8", "19", "10", "5"]), "lines": lines}


def totals(inv):
    inv["net"] = sum(l["total"] for l in inv["lines"])
    inv["tax"] = (inv["net"] * Decimal(inv["rate"]) / 100).quantize(CENT)
    inv["gross"] = inv["net"] + inv["tax"]


def honest_invoice(r, order, number):
    """What a supplier would really send: right, with the small differences the rules allow."""
    lines = [{"code": l["item_code"], "text": l["description"], "qty": Decimal(l["quantity"]), "price": Decimal(l["unit_price"])}
             for l in order["lines"]]
    if len(lines) > 2 and r.random() < 0.15:
        lines.pop(r.randrange(len(lines)))  # part delivery
    if r.random() < 0.2:
        line = r.choice(lines)
        line["price"] = (line["price"] * Decimal(r.choice(["0.97", "1.03"]))).quantize(CENT)  # within the 5% tolerance
    for l in lines:
        l["total"] = (l["qty"] * l["price"]).quantize(CENT)
    vendor = order["vendor"]
    if r.random() < 0.15:
        vendor = vendor.rsplit(" ", 1)[0]  # legal form left out
    inv = {"number": f"{r.choice(['INV-', 'SI', '', 'A/'])}{number}{r.randint(100, 999)}", "date": str(date(2026, 1, 5) + timedelta(r.randrange(320))),
           "po": order["number"], "vendor": vendor, "currency": order["currency"], "rate": order["rate"], "lines": lines, "fee": None}
    totals(inv)
    return inv


def plant(r, problem, inv, order):
    line = r.choice(inv["lines"])
    others = [t for t in ITEMS[order["trade"]] if t not in {l["description"] for l in order["lines"]}]
    if problem in ("price_over", "price_extreme"):
        ordered = next(Decimal(l["unit_price"]) for l in order["lines"] if l["item_code"] == line["code"])
        low, high = (107, 140) if problem == "price_over" else (165, 300)
        line["price"] = (ordered * r.randint(low, high) / 100).quantize(CENT)
    elif problem == "quantity_over":
        line["qty"] += r.choice([1, 2, 5, 10])
    elif problem == "extra_line":
        inv["lines"].append({"code": f"X{r.randint(1000, 9999)}", "text": r.choice(others), "qty": Decimal(r.randint(1, 5)),
                             "price": Decimal(r.randint(500, 9000)) / 100})
    elif problem == "line_billed_twice":
        inv["lines"].append(dict(line))
    elif problem == "item_swapped":
        line.update(code=f"X{r.randint(1000, 9999)}", text=r.choice(others))
    elif problem == "tax_rate_wrong":
        inv["rate"] = r.choice([x for x in ("20", "8", "19", "10", "5", "25") if x != order["rate"]])
    elif problem == "currency_wrong":
        inv["currency"] = r.choice([c for c in SYMBOL if c != order["currency"]])
    elif problem == "po_unknown":
        inv["po"] = inv["po"][:-2] + "00X"
    elif problem == "po_missing":
        inv["po"] = None
    elif problem == "vendor_wrong":
        inv["vendor"] = f"{r.choice([f for f in FIRST if f not in order['vendor']])} {TRADE[order['trade']]} Ltd"
    for l in inv["lines"]:
        l["total"] = (l["qty"] * l["price"]).quantize(CENT)
    extra = Decimal(r.randint(500, 9000)) / 100
    if problem == "line_total_wrong":
        line["total"] += extra
    totals(inv)
    if problem == "subtotal_wrong":
        inv["net"] += extra
        inv["tax"] = (inv["net"] * Decimal(inv["rate"]) / 100).quantize(CENT)
        inv["gross"] = inv["net"] + inv["tax"]
    elif problem == "tax_amount_wrong":
        inv["tax"] += extra
        inv["gross"] += extra
    elif problem in ("total_wrong", "hidden_fee"):
        inv["gross"] += extra
        inv["fee"] = extra if problem == "hidden_fee" else None


def page(inv, look, scan):
    e = html.escape

    def money(v, always=False):
        text = f"{v:,.2f}"
        if look["money"] == "symbol":
            return SYMBOL[inv["currency"]] + text
        return f"{inv['currency']} {text}" if look["money"] == "code before" or always else text

    details = [(look["number"], inv["number"]), (look["date"], date.fromisoformat(inv["date"]).strftime(look["date_format"]))]
    if inv["po"]:
        details.append((look["po"], inv["po"]))
    if look["details"] == "table":
        block = "<table class=d>" + "".join(f"<tr><td>{e(k)}{look['colon']}</td><td>{e(v)}</td></tr>" for k, v in details) + "</table>"
    elif look["details"] == "stacked":
        block = "<table class=d><tr>" + "".join(f"<th>{e(k)}</th>" for k, _ in details) + "</tr><tr>" + "".join(f"<td>{e(v)}</td>" for _, v in details) + "</tr></table>"
    else:
        block = "".join(f"<p>{e(k)}{look['colon']} {e(v)}</p>" for k, v in details)
    right = {"qty", "price", "total"}
    head = "".join(f"<th class={'r' if c in right else 'l'}>{e('#' if c == 'pos' else look[c])}</th>" for c in look["columns"])
    rows = ""
    for i, l in enumerate(inv["lines"], 1):
        cells = {"pos": str(i), "code": l["code"], "text": l["text"], "qty": f"{l['qty']:f}", "price": money(l["price"]), "total": money(l["total"])}
        rows += "<tr>" + "".join(f"<td class={'r' if c in right else 'l'}>{e(cells[c])}</td>" for c in look["columns"]) + "</tr>"
    sums = [(look["net"], money(inv["net"])), (look["rate"].format(tax=look["tax"], rate=inv["rate"]), money(inv["tax"]))]
    if inv["fee"]:
        sums.append(("Handling fee", money(inv["fee"])))
    sums.append((look["gross"], money(inv["gross"], always=True)))
    border = {"grid": "th,td{border:1px solid #888}", "rules": "th{border-bottom:2px solid #333}td{border-bottom:1px solid #ccc}", "none": ""}[look["lines"]]
    seller = f"<div><h2>{e(inv['vendor'])}</h2><p>{e(inv['address'])}</p></div>"
    title = f"<div><h1>{e(look['title'])}</h1>{block}</div>"
    top = title + seller if look["reverse"] else seller + title
    worn = "body{filter:grayscale(1) blur(.45px);transform:rotate(.35deg)}" if scan else ""
    return f"""<!doctype html><html lang=en><meta charset=utf-8><style>@page{{size:A4;margin:0}}
body{{margin:0;padding:14mm;font:{look['size']} {look['font']};color:#111}}h1{{font-size:18pt;margin:0 0 2mm;color:{look['accent']}}}h2{{font-size:14pt;margin:0 0 1mm}}
p{{margin:0 0 1mm}}.top{{display:flex;justify-content:space-between;margin-bottom:8mm}}table{{border-collapse:collapse}}th,td{{padding:1.8mm 2.5mm}}
.i{{width:100%;margin:7mm 0}}.l{{text-align:left}}.r{{text-align:right}}{border}.d td,.d th{{border:0;padding:.6mm 4mm .6mm 0;text-align:left}}
.s{{margin-left:auto}}.s td{{border:0}}{worn}</style>
<div class=top>{top}</div><p><b>{e(look['buyer'])}{look['colon']}</b></p><p>Alder &amp; Finch Ltd</p><p>Unit 4, Mill Quay, Bristol BS1 9XX</p>
<table class=i><tr>{head}</tr>{rows}</table>
<table class=s>{''.join(f'<tr><td class=l>{e(k)}{look["colon"]}</td><td class=r>{e(v)}</td></tr>' for k, v in sums)}</table>
<p style="margin-top:14mm;font-size:8pt;color:#555">Synthetic invoice for testing. The companies are invented.</p></html>"""


def cases():
    number, planted = 1000, {"dev": 0, "holdout": 0}
    for split, layouts in LAYOUTS.items():
        for n in layouts:
            for i in range(CORRECT + WRONG):
                number += 1
                r = random.Random(f"case-{number}")
                order = make_order(r, number)
                inv = honest_invoice(r, order, number)
                inv["address"] = f"{r.randint(1, 240)} {r.choice(STREETS)}, {r.choice(CITIES)}"
                problem = before = None
                if i >= CORRECT:
                    problem = list(PROBLEMS)[planted[split] % len(PROBLEMS)]
                    planted[split] += 1
                    if problem in ("duplicate", "order_billed_again"):
                        before = {**inv, "number": inv["number"] if problem == "duplicate" else f"{inv['number']}7"}
                    else:
                        plant(r, problem, inv, order)
                yield {"id": f"{split}-{number}", "split": split, "layout": n, "problem": problem, "scan": r.random() < 0.2,
                       "expected_checks": PROBLEMS.get(problem, []), "order": order}, inv, before


if __name__ == "__main__":
    out = Path(sys.argv[1])
    (out / "files").mkdir(parents=True, exist_ok=True)
    listed = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        tab = browser.new_page(viewport={"width": 794, "height": 1123}, device_scale_factor=2)
        for case, inv, before in cases():
            look = layout(case["layout"])
            for key, content in (("before", before), ("file", inv)):
                if not content:
                    continue
                scan = case["scan"] and key == "file"
                name = f"{case['id']}{'-first' if key == 'before' else ''}.{'png' if scan else 'pdf'}"
                tab.set_content(page(content, look, scan))
                if scan:
                    tab.screenshot(path=out / "files" / name)
                else:
                    tab.pdf(path=out / "files" / name, prefer_css_page_size=True)
                case[key] = name
            printed = {k: inv[k] for k in ("number", "date", "po", "vendor", "currency", "rate", "net", "tax", "gross")}
            case["printed"] = {**printed, "lines": [{k: l[k] for k in ("qty", "price", "total")} for l in inv["lines"]]}
            listed.append(case)
        browser.close()
    (out / "cases.json").write_text(json.dumps(listed, indent=1, default=str), encoding="utf-8")
    print(len(listed), "invoices,", sum(c["problem"] is None for c in listed), "of them right")
