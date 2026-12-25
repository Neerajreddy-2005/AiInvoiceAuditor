"""Makes the 10 sample invoices in data/incoming. Every company, person and transaction in them is invented.

The matching purchase orders are in backend/Database/supabase/setup.sql. The planted errors are listed in the README.
Needs Chrome, python-docx and Pillow:  python data/make_samples.py [output folder]
"""
import html
import json
import random
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

import docx
from PIL import Image, ImageFilter

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "incoming"
NOTE = {"en": "Synthetic sample. The companies and the transaction are invented.",
        "es": "Muestra sintética. Las empresas y la operación son inventadas.",
        "de": "Synthetisches Muster. Firmen und Vorgang sind erfunden."}
BUYER = ["Alder & Finch Ltd", "Unit 4, Mill Quay", "Bristol BS1 9XX"]

STYLES = {
    "band": "body{font-family:Arial}header{background:#1f3a5f;color:#fff;padding:9mm 12mm;margin:-14mm -14mm 9mm}"
            "th{background:#e8edf3}",
    "plain": "body{font-family:Georgia}header{border-bottom:2px solid #333;padding-bottom:4mm;margin-bottom:8mm}"
             "th{border-bottom:1.5px solid #333}td{border-bottom:1px solid #ccc}",
    "accent": "body{font-family:Verdana;font-size:9.5pt}header{border-left:5mm solid #b3541e;padding-left:5mm;margin-bottom:9mm}"
              "th{color:#b3541e;border-bottom:1px solid #b3541e}",
    "grid": "body{font-family:Calibri;font-size:11.5pt}header{margin-bottom:8mm}th,td{border:1px solid #777}",
}
BASE = ("@page{size:A4;margin:0}body{margin:0;padding:14mm;font-size:10.5pt;color:#111}h1{font-size:19pt;margin:0 0 1mm}"
        "header p,.b p{margin:0 0 1mm}.b{display:flex;justify-content:space-between;margin-bottom:9mm}"
        "table{width:100%;border-collapse:collapse;margin-bottom:7mm}th,td{padding:2mm;text-align:left}"
        ".n{text-align:right}.t{margin-left:auto;width:75mm}.t p{display:flex;justify-content:space-between;margin:0 0 1.5mm}"
        ".t p:last-child{font-weight:bold;font-size:12.5pt}footer{margin-top:16mm;font-size:8pt;color:#555}")


def page(style, lang, vendor, address, title, details, buyer_label, head, rows, totals, extra=""):
    e = html.escape
    cell = lambda tag, i, v: f"<{tag}{' class=n' if head[i][1] else ''}>{e(v)}</{tag}>"
    return (f"<!doctype html><html lang={lang}><meta charset=utf-8><title>{e(title)}</title><style>{BASE}{STYLES[style]}</style>"
            f"<header><h1>{e(vendor)}</h1><p>{e(address)}</p></header>"
            f"<div class=b><div><p><b>{e(buyer_label)}:</b></p>{''.join(f'<p>{e(b)}</p>' for b in BUYER)}</div>"
            f"<div><p><b>{e(title)}</b></p>{''.join(f'<p>{e(k)}: {e(v)}</p>' for k, v in details)}</div></div>"
            f"<table><tr>{''.join(cell('th', i, h[0]) for i, h in enumerate(head))}</tr>"
            + "".join(f"<tr>{''.join(cell('td', i, v) for i, v in enumerate(r))}</tr>" for r in rows)
            + f"</table><div class=t>{''.join(f'<p><span>{e(k)}</span><span>{e(v)}</span></p>' for k, v in totals)}</div>"
              f"<p>{e(extra)}</p><footer>{e(NOTE[lang])}</footer></html>")


def chrome(source, target, option):
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "page.html"
        file.write_text(source, encoding="utf-8")
        subprocess.run([CHROME, "--headless", "--disable-gpu", "--no-pdf-header-footer", f"--user-data-dir={folder}/profile",
                        "--window-size=794,1123", "--force-device-scale-factor=2", f"--{option}={target}", file.as_uri()],
                       check=True, capture_output=True, timeout=60)


def scan(source, target):
    """The page as a scanner would deliver it: slightly turned, grey and speckled."""
    with tempfile.TemporaryDirectory() as folder:
        shot = Path(folder) / "page.png"
        chrome(source, shot, "screenshot")
        image = Image.open(shot).convert("L").rotate(0.4, fillcolor=250, resample=Image.BICUBIC).filter(ImageFilter.GaussianBlur(0.6))
    noise, pixels = random.Random(7), image.load()
    for _ in range(9000):
        pixels[noise.randrange(image.width), noise.randrange(image.height)] = noise.randrange(120, 220)
    image.save(target, **({"resolution": 192} if target.suffix == ".pdf" else {"optimize": True}))


def money(value, symbol="", style="en"):
    text = f"{Decimal(value):,.2f}"
    if style == "de":
        text = text.translate(str.maketrans(",.", ".,"))
        return f"{text} {symbol}".strip()
    return symbol + text


def build(lines, rate, symbol, order, style="en", total_extra="0"):
    """Rows in the wanted column order, plus net, tax and total. The arithmetic is right unless total_extra is given."""
    rows, net = [], Decimal(0)
    for code, text, quantity, price in lines:
        line_total = Decimal(quantity) * Decimal(price)
        net += line_total
        values = {"code": code, "text": text, "qty": str(quantity), "price": money(price, symbol, style),
                  "total": money(line_total, symbol, style)}
        rows.append([values[c] for c in order])
    tax = (net * Decimal(rate) / 100).quantize(Decimal("0.01"))
    return rows, *(money(v, symbol, style) for v in (net, tax, net + tax + Decimal(total_extra)))


FULL = ["code", "text", "qty", "price", "total"]
HEAD = [("Item Code", 0), ("Description", 0), ("Qty", 1), ("Unit Price", 1), ("Total", 1)]


def samples():
    # 1. One price above the order: 56.00 instead of 48.00.
    rows, net, tax, total = build([("OFF-110", "Mesh office chair", 12, "145.00"), ("OFF-125", "Height-adjustable desk", 6, "310.00"),
                                   ("OFF-140", "Monitor arm", 12, "56.00")], 20, "£", FULL)
    yield "INV_01_office_furniture.pdf", page(
        "band", "en", "Thornbury Office Supply Ltd", "18 Foundry Lane, Leeds, UK", "Invoice",
        [("Invoice No", "TOS-3107"), ("Invoice Date", "7 September 2026"), ("PO Number", "PO-2401")], "Bill to", HEAD, rows,
        [("Subtotal:", net), ("VAT (20%):", tax), ("Total:", total)], "Payment within 30 days."), \
        ("accounts@thornburyoffice.example.com", "Invoice TOS-3107 for PO-2401", "2026-09-07T09:12:00Z", "en")

    # 2. Correct, without item codes and with the price before the quantity.
    order = ["text", "price", "qty", "total"]
    rows, net, tax, total = build([("NET-210", "24-port network switch", 4, "289.00"), ("NET-225", "Cat6 patch cable, blue", 60, "4.25")],
                                  8, "$", order)
    network = page(
        "plain", "en", "Cedar Ridge Electronics Inc.", "2210 Alpine Street, Boulder, USA", "Invoice",
        [("Invoice #", "CR-88214"), ("Date", "14 September 2026"), ("PO", "PO-2402")], "Ship to",
        [("Item", 0), ("Price", 1), ("Quantity", 1), ("Amount", 1)], rows,
        [("Subtotal:", net), ("Tax (8%):", tax), ("Total Amount Due:", total)], "Thank you for your order.")
    yield "INV_02_network_equipment.pdf", network, \
        ("billing@cedarridge.example.com", "Invoice CR-88214", "2026-09-14T15:40:00Z", "en")

    # 3. Correct, in Spanish.
    rows, net, tax, total = build([("PAP-310", "Papel A4 reciclado, caja", 40, "18.50"), ("PAP-325", "Carpetas de archivo", 150, "1.20")],
                                  21, "€", FULL)
    yield "INV_03_papeleria_es.pdf", page(
        "accent", "es", "Papelería Montalvo S.L.", "Calle de la Aurora 27, Zaragoza, España", "Factura",
        [("Factura No", "PM-2026-0418"), ("Fecha", "21 de septiembre de 2026"), ("Referencia de pedido", "PO-2403")], "Cliente",
        [("Código", 0), ("Descripción", 0), ("Cantidad", 1), ("Precio", 1), ("Total", 1)], rows,
        [("Subtotal:", net), ("IVA (21%):", tax), ("Total:", total)], "Pago por transferencia a 30 días."), \
        ("facturas@papeleriamontalvo.example.com", "Factura PM-2026-0418 - Pedido PO-2403", "2026-09-21T10:05:00Z", "es")

    # 4. Correct, in German, with decimal commas.
    rows, net, tax, total = build([("WZG-410", "Akku-Bohrschrauber 18 V", 8, "164.90"), ("WZG-425", "Bohrersatz 19-teilig", 8, "39.50"),
                                   ("WZG-430", "Werkzeugkoffer", 8, "72.00")], 19, "€", FULL, "de")
    yield "INV_04_werkzeuge_de.pdf", page(
        "grid", "de", "Brückner Werkzeuge GmbH", "Lindenhof 12, Kassel, Deutschland", "Rechnung",
        [("Rechnungsnummer", "BW-20931"), ("Rechnungsdatum", "28.09.2026"), ("Bestellnummer", "PO-2404")], "Kunde",
        [("Artikel-Nr", 0), ("Beschreibung", 0), ("Menge", 1), ("Einzelpreis", 1), ("Gesamt", 1)], rows,
        [("Zwischensumme:", net), ("MwSt (19%):", tax), ("Gesamtbetrag:", total)], "Zahlbar innerhalb von 14 Tagen."), \
        ("rechnung@brueckner-werkzeuge.example.com", "Rechnung BW-20931 zu PO-2404", "2026-09-28T07:55:00Z", "de")

    # 5. A scan with no currency printed and a tax amount without its rate.
    rows, net, tax, total = build([("CAT-510", "Working lunch platter", 14, "11.50"), ("CAT-525", "Coffee and tea service", 2, "38.00")],
                                  20, "", ["text", "qty", "price", "total"])
    yield "INV_05_catering_scan.png", page(
        "plain", "en", "Harbour Lane Catering", "5 Harbour Lane, Bristol, UK", "Invoice",
        [("Invoice No", "HL-1186"), ("Date", "05-Oct-2026"), ("PO", "PO-2405")], "Bill to",
        [("Description", 0), ("Qty", 1), ("Price", 1), ("Total", 1)], rows,
        [("Subtotal", net), ("Tax", tax), ("Total", total)]), \
        ("office@harbourlane.example.com", "Catering invoice HL-1186", "2026-10-05T16:20:00Z", "en")

    # 6. No invoice number.
    rows, net, tax, total = build([("PRT-610", "Product brochure, 16 pages", 2000, "42.00"), ("PRT-625", "Roll-up banner", 6, "2350.00")],
                                  18, "₹", FULL)
    yield "INV_06_print_no_number.pdf", page(
        "band", "en", "Sahyadri Print Works", "41 Baner Road, Pune, India", "Tax Invoice",
        [("Invoice Date", "12 October 2026"), ("PO Number", "PO-2406")], "Bill to", HEAD, rows,
        [("Subtotal:", net), ("GST (18%):", tax), ("Total:", total)], "Goods once sold can be exchanged within 7 days."), \
        ("accounts@sahyadriprint.example.com", "Brochures and banners - PO-2406", "2026-10-12T06:30:00Z", "en")

    # 7. Word file: 30 visits billed, 24 ordered.
    rows, net, tax, total = build([("CLN-710", "Office cleaning visit", 30, "85.00"), ("CLN-725", "Window cleaning", 2, "140.00")],
                                  20, "£", FULL)
    yield "INV_07_cleaning.docx", (
        ["Northgate Cleaning Services Ltd", "9 Station Parade, Bath, UK", "", "Invoice No: NG-5520", "Invoice Date: 19 October 2026",
         "PO Number: PO-2407", "", f"Subtotal: {net}", f"VAT (20%): {tax}", f"Total: {total}", "", NOTE["en"]],
        [[h[0] for h in HEAD], *rows]), \
        ("invoices@northgatecleaning.example.com", "Invoice NG-5520", "2026-10-19T11:48:00Z", "en")

    # 8. Gloves at 8.90 instead of 4.90: far above the order.
    rows, net, tax, total = build([("SAF-810", "Cut-resistant gloves, pair", 200, "8.90"), ("SAF-825", "Safety goggles", 50, "12.75")],
                                  8, "$", FULL)
    yield "INV_08_safety_gear.pdf", page(
        "accent", "en", "Pinecrest Safety Gear LLC", "760 Mill Road, Dayton, USA", "Invoice",
        [("Invoice No", "PSG-40277"), ("Invoice Date", "26 October 2026"), ("PO Number", "PO-2408")], "Bill to", HEAD, rows,
        [("Subtotal:", net), ("Tax (8%):", tax), ("Total:", total)], "Net 30."), \
        ("ar@pinecrestsafety.example.com", "Invoice PSG-40277 / PO-2408", "2026-10-26T13:02:00Z", "en")

    # 9. The total is 100.00 more than net plus tax.
    rows, net, tax, total = build([("PKG-910", "Double-wall carton, medium", 500, "1.85"), ("PKG-925", "Kraft paper tape, roll", 72, "3.40")],
                                  8, "$", FULL, total_extra="100")
    yield "INV_09_packaging.pdf", page(
        "grid", "en", "Lakeshore Packaging Inc.", "1405 Shoreline Drive, Duluth, USA", "Invoice",
        [("Invoice No", "LP-7731"), ("Invoice Date", "2 November 2026"), ("PO Number", "PO-2409")], "Bill to", HEAD, rows,
        [("Subtotal:", net), ("Tax (8%):", tax), ("Total:", total)], "Please quote the invoice number when paying."), \
        ("billing@lakeshorepackaging.example.com", "Invoice LP-7731", "2026-11-02T14:27:00Z", "en")

    # 10. Invoice 2 again, as an image-only PDF.
    yield "INV_10_network_equipment_scan.pdf", network, None


def save(name, content, mail):
    target = OUT / name
    if target.suffix == ".docx":
        document = docx.Document()
        for text in content[0][:7]:
            document.add_paragraph(text)
        table = document.add_table(rows=0, cols=5, style="Table Grid")
        for values in content[1]:
            for cell, value in zip(table.add_row().cells, values):
                cell.text = value
        for text in content[0][7:]:
            document.add_paragraph(text)
        document.save(target)
    elif "scan" in name:
        scan(content, target)
    else:
        chrome(content, target, "print-to-pdf")
    if mail:
        details = dict(zip(("sender", "subject", "received_timestamp", "language"), mail), attachments=[name])
        target.with_name(target.stem + ".meta.json").write_text(json.dumps(details, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for sample in samples():
        save(*sample)
        print(sample[0])
