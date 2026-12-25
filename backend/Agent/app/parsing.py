"""Raw invoice text -> structured fields (deterministic, no LLM).

Handles the label vocabularies, date formats and table layouts of English,
Spanish and German invoices: pipe tables, whitespace tables from OCR in any
column order, side-by-side columns merged into one line, and single-item
key/value invoices.

Rules:
  * a value is only recorded if it is printed in the text; otherwise NULL
  * currency is never inferred from a country or vendor
  * anything labelled but not mapped to a column goes to `extras` (JSONB)
"""
import re
import unicodedata
from collections import Counter
from contextvars import ContextVar
from datetime import date
from decimal import Decimal, InvalidOperation
from difflib import get_close_matches

DEFAULT_SYMBOL_MAP = {"$": "USD", "€": "EUR", "₹": "INR", "£": "GBP"}
CURRENCY_CODES = {"USD", "EUR", "GBP", "INR", "VND", "JPY", "CHF", "AUD", "CAD", "CNY", "SGD", "AED"}
SYMBOLS = "$€£₹"

MONTHS = {
    # English
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4,
    "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9,
    "sep": 9, "sept": 9, "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
    # Spanish
    "enero": 1, "ene": 1, "febrero": 2, "marzo": 3, "abril": 4, "abr": 4, "mayo": 5, "junio": 6,
    "julio": 7, "agosto": 8, "ago": 8, "septiembre": 9, "setiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12, "dic": 12,
    # German
    "januar": 1, "jänner": 1, "februar": 2, "märz": 3, "maerz": 3, "mrz": 3, "mai": 5, "juni": 6,
    "juli": 7, "oktober": 10, "okt": 10, "dezember": 12, "dez": 12,
}

I = re.IGNORECASE

# Header field rules, tried in order on each line. Order matters:
# "Invoice Date: ..." must be claimed by invoice_date before invoice_number.
FIELD_RULES = [
    ("invoice_date", re.compile(
        r"^(?:(?:invoice|issue|billing)\s*date|date\s*of\s*(?:invoice|issue)|date"
        r"|fecha(?:\s+de\s+(?:la\s+)?(?:factura|emisi[oó]n))?"
        r"|(?:rechnungs?|beleg)\s*-?\s*datum|datum)\s*[:.]?\s*(?P<v>.+)$", I)),
    ("invoice_number", re.compile(
        # [il1|] tolerates OCR confusions such as "lnvoice" / "InvoLce" / "1D"
        r"^(?:[il1|]nvo[il1|]ce\s*(?:no|number|nr|num|[il1|]d\b|#)?|factura\s*(?:no|n[º°o]|n[uú]m(?:ero)?|#)?"
        r"|(?:rechnungs?|beleg)\s*-?\s*(?:nummer|nr)|bill\s*(?:no|number))\s*[.:#]?\s*[:#]?\s*"
        r"(?P<v>[A-Z0-9][A-Z0-9\-/_.]*)\s*$", I)),
    ("po_number", re.compile(
        r"^(?:(?:customer\s*)?p\.?\s?o\.?(?:\s*(?:reference|ref|no|number|nr|#))?|purchase\s*order(?:\s*(?:no|number|ref))?"
        r"|your\s*order\s*(?:no|number)|referencia\s*de\s*pedido|n[º°o]?\s*(?:de\s*)?pedido|pedido|bestell\s*-?\s*(?:nummer|nr|ung))"
        r"\s*[.:#]?\s*[:#]?\s*(?P<v>[A-Z0-9][A-Z0-9\-/_]*)\s*$", I)),
    ("subtotal_amount", re.compile(
        r"^(?:sub[\s_-]*total|zwischensumme|nettobetrag|rechnungssumme\s*ohne\s*ust\.?|base\s*imponible"
        r"|net\s*(?:amount|total)|amount\s*before\s*tax)\s*[:]?\s*(?P<v>.+)$", I)),
    ("tax", re.compile(
        r"^(?:(?:sales\s*)?tax|vat|gst|iva|mwst|ust|igv|umsatzsteuer|steuerbetrag(?:\s*in\s*[A-Z]{3})?)\b\.?(?:\s*:\s*vat)?"
        r"\s*(?:\(?\s*(?P<rate>\d+(?:[.,]\d+)?)\s*%\s*\)?)?"
        r"\s*[:]?\s*(?P<v>.+)$", I)),
    ("total_amount", re.compile(
        r"^(?P<label>total\s*amount\s*due|amount\s*due|grand\s*total|total\s*due|invoice\s*total"
        r"|total\s*amount|total\s*payable|gesamtbetrag|rechnungsbetrag|gesamtsumme|bruttosumme|importe\s*total"
        r"|total\s*a\s*pagar|balance[\s_]*due|due[\s_]*amount|zahlbetrag|total)"
        r"\s*[:]?\s*(?P<v>.+)$", I)),
]

# What is left to pay can be less than the invoice total, so it only counts when no total is printed.
TOTAL_PRIORITY = {"total": 1, "balance due": 0, "due amount": 0, "zahlbetrag": 0}

# "Handelsrechnung (380) Nr. 471102 vom 05.03.2018"
TITLE_WITH_NUMBER = re.compile(
    r"^\w*(?:rechnung|gutschrift|korrektur)\s*(?:\(\d+\)\s*)?nr\.?\s*(?P<number>[A-Z0-9][A-Z0-9\-/_.]*)"
    r"\s+vom\s+(?P<date>\S.*)$", I)

# OCR joins side-by-side blocks into one line ("Buyer: Ana Ruiz Date: 26-Feb-2020"), so a line is cut before each of these.
LABEL_START = re.compile(
    r"\b(?:invoice\s*(?:date|number|no|[il1|]d)\b|invoice\s*#|(?:issue|billing)\s*date\b"
    r"|customer\s*po\b|sales\s*tax\b|p\.?o\.?\s*number\b|due\s*date\b|sub[\s_]*total\b"
    r"|balance[\s_]*due\b|due[\s_]*amount\b|bill[\s_]*to\s*:|ship[\s_]*to\s*:|gstin\b|tax\s*:\s*vat\b"
    r"|factura\s*n(?:o|[º°]|[uú]m(?:ero)?)\b|fecha(?:\s+de\s+(?:la\s+)?(?:factura|emisi[oó]n))?\s*:|referencia\s*de\s*pedido\b"
    r"|(?:rechnungs?|beleg|bestell)\s*-?\s*(?:nummer|nr|datum)\b|datum\s*:"
    r"|(?:gst|vat|tax|discount)\s*\(\s*\d|(?:buyer|address|tel|e-?mail|site|date|total|tax)\s*:)", I)
# "Delivery Date:" or "Original Invoice No:" is a different field, not this one.
QUALIFIED = re.compile(
    r"\b(?:due|delivery|ship\w*|order|payment|service|start|end|expiry|value|tax|print\w*|period|supply|original|related"
    r"|previous|before|your|the|credit|line|net|sub|discount|group|page|of|bank|reference)[\s_.-]*$", I)

# Labels in one row with their values in the row below ("Invoice # Invoice Date" over "A-17 02-Mar-2026").
STACKED_LABEL = re.compile(
    r"(?P<due>due\s*date)|(?P<date>(?:(?:invoice|issue|billing)\s*)?date(?:\s*of\s*(?:invoice|issue))?)"
    r"|(?P<number>invoice\s*(?:no\b|number|id\b|#))"
    r"|(?P<po>(?:customer\s*)?p\.?o\.?(?:\s*(?:no\b|number|#))?(?!\w)|purchase\s*order|your\s*order\s*no\b)", I)

SELLER_LABEL = re.compile(r"^(?:seller|vendor|supplier|sold\s*by|verk[äa]ufer|lieferant|proveedor|vendedor)"
                          r"(?:\s*:\s*(?P<v>.*))?$", I)
BUYER_LABEL = re.compile(r"^(?:(?:bill|ship|sold|invoice)[\s_]*to|buyer|customer(?!\s*po\b)|client|k[äa]ufer|cliente|kunde)\b[^:]*:?\s*(?P<v>.*)$", I)
TITLE_WORDS = re.compile(r"\b(?:tax|commercial|proforma|sales)\s+inv\w*|\binvoice\b|\brechnung\b|\bfactura\b", I)
NOT_A_VENDOR = re.compile(r"\b(?:thank|terms|bank|branch|please|contact|page|seite|payment|stylesheet|www|https?)\b|@|^\d+\s", I)

GENERIC_LABEL = re.compile(r"^(?P<k>[A-Za-zÀ-ÿ][\wÀ-ÿ .()/'#-]{1,40}?)\s*:{1,2}\s*(?P<v>\S.*)$")
PO_PATTERN = re.compile(r"\bPO[-\s]?(\d{3,})\b", I)

AMOUNT_RE = re.compile(
    r"^\s*(?:(?P<pre>[A-Z]{3}|[$€£₹])\s*)?(?P<num>-?\d[\d.,']*)\s*(?P<post>[A-Z]{3}|[$€£₹])?\s*$")

# Single-item invoices written as key/value pairs
KV_ITEM_RULES = {
    "item_code": re.compile(r"^(?:item\s*code|sku|c[oó]digo|artikel(?:code|nummer|-nr))\s*[:]\s*(?P<v>.+)$", I),
    "description": re.compile(r"^(?:description|descripci[oó]n|beschreibung|bezeichnung|item)\s*[:]\s*(?P<v>.+)$", I),
    "quantity": re.compile(r"^(?:quantity|qty|cantidad|menge|anzahl)\s*[:]\s*(?P<v>.+)$", I),
    "unit_price": re.compile(r"^(?:unit\s*price|price|precio(?:\s*unitario)?|einzelpreis|preis)\s*[:]\s*(?P<v>.+)$", I),
    "line_total": re.compile(r"^(?:line\s*total|amount|importe|betrag|gesamtpreis)\s*[:]\s*(?P<v>.+)$", I),
}

HEADER_CELLS = {
    "item_code": {"item code", "code", "codigo", "artikelcode", "artikelnummer", "artikel-nr", "art.-nr",
                  "sku", "item no", "item #", "id", "part no.", "ref"},
    "description": {"description", "descripcion", "beschreibung", "bezeichnung", "item", "articulo",
                    "concepto", "leistung", "charge description", "item name", "items", "product", "details"},
    "quantity": {"qty", "quantity", "cantidad", "cant", "menge", "anzahl"},
    "unit_price": {"unit price", "unit", "price", "precio", "precio unitario", "preis", "einzelpreis", "nettopreis",
                   "rate"},
    "line_total": {"total", "line total", "amount", "importe", "gesamt", "betrag", "gesamtpreis",
                   "nettobetrag"},
    # Recognised so that the other columns keep their places; not stored.
    "position": {"#", "pos"},
    "tax": {"tax", "vat", "gst", "iva", "mwst", "steuersatz", "ust."},
}
HEADER_NAMES = {name: field for field, names in HEADER_CELLS.items() for name in names}
HEADER_WORD = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(n) for n in sorted(HEADER_NAMES, key=len, reverse=True))
                         + r")(?!\w)")

MAX_ROW_CHARS = 500
MAX_LINE_CHARS = 2000
ROW_NOISE = " .,;:_|'\"`„“‚‘"
ROW_NUMBER = re.compile(r"[$€£₹]?-?\d[\d.,]*(?:[$€£₹]|%)?")
ROW_CURRENCY = re.compile(r"\b(?:{0})\s*(?=\d)|(?<=\d)\s*(?:{0})\b".format("|".join(sorted(CURRENCY_CODES))))
ROW_CODE = re.compile(r"(?=\S*\d)[A-Z0-9][\w/-]*", I)
UNIT_WORDS = {"stk", "st", "std", "kwh", "kg", "pcs", "pc", "units", "unit", "hrs", "h"}


def _fold(text: str) -> str:
    """lowercase, strip accents: 'Descripción' -> 'descripcion'"""
    norm = unicodedata.normalize("NFKD", text)
    return "".join(c for c in norm if not unicodedata.combining(c)).lower().strip()


# ---------------------------------------------------------------- values

# Set while reading a document whose decimals use a comma: there, 1.500 means 1500.
_dot_groups_thousands: ContextVar[bool] = ContextVar("dot_groups_thousands", default=False)


def _uses_decimal_comma(text: str) -> bool:
    without_dates = re.sub(r"\b\d{1,2}\.\d{1,2}\.\d{2,4}\b", " ", text)
    return (re.search(r"\d,\d{1,2}(?!\d)", without_dates) is not None
            and re.search(r"\d\.\d{1,2}(?!\d)", without_dates) is None)


def parse_number(raw: str) -> Decimal | None:
    s = raw.strip().replace("'", "").replace(" ", "")
    if not s or not re.search(r"\d", s):
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):   # 1.234,56
            s = s.replace(".", "").replace(",", ".")
        else:                             # 1,234.56
            s = s.replace(",", "")
    elif re.fullmatch(r"-?\d{1,3}([.,])\d{3}(?:\1\d{3})*\1\d{2}", s):
        # 3.294.40: two digits can't be a group of thousands, so OCR misread the other separator.
        s = re.sub(r"[.,]", "", s[:-3]) + "." + s[-2:]
    elif "," in s:
        parts = s.split(",")
        # Only a group of three can be thousands: 86,5500 is a price with four decimals.
        decimal = len(parts) == 2 and (len(parts[1]) != 3 or _dot_groups_thousands.get())
        s = s.replace(",", ".") if decimal else s.replace(",", "")
    elif s.count(".") > 1 or (_dot_groups_thousands.get() and re.fullmatch(r"-?\d{1,3}\.\d{3}", s)):
        s = s.replace(".", "")
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def parse_amount(raw: str, symbol_map: dict | None = None) -> tuple[Decimal | None, str | None]:
    """'$1,470.00' -> (Decimal('1470.00'), 'USD'). Rejects anything that is not just an amount."""
    symbol_map = symbol_map or DEFAULT_SYMBOL_MAP
    m = AMOUNT_RE.match(raw)
    if not m:
        return None, None
    currency = None
    for token in (m.group("pre"), m.group("post")):
        if not token:
            continue
        if token in symbol_map:
            currency = symbol_map[token]
        elif token.upper() in CURRENCY_CODES:
            currency = token.upper()
        else:
            return None, None  # e.g. "VAT 330,526.00" is not an amount
    return parse_number(m.group("num")), currency


def parse_quantity(raw: str) -> Decimal | None:
    m = re.search(r"-?\d[\d.,]*", raw)
    return parse_number(m.group(0)) if m else None


def _month(token: str) -> int | None:
    """Month name -> number; tolerates one OCR-misread letter ("MOY" -> May)."""
    token = token.lower()
    if token in MONTHS:
        return MONTHS[token]
    if len(token) < 3:
        return None
    close = get_close_matches(token, MONTHS.keys(), n=2, cutoff=0.6)
    candidates = {MONTHS[c] for c in close}
    return candidates.pop() if len(candidates) == 1 else None


def parse_date(raw: str, day_first: bool = True) -> date | None:
    v = re.sub(r"\s+", " ", raw).strip()[:MAX_LINE_CHARS]
    try:
        m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", v)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = re.search(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})\b", v)
        if m:
            a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            d, mo = (a, b) if day_first else (b, a)
            if mo > 12 and d <= 12:
                d, mo = mo, d
            return date(y + 2000 if y < 100 else y, mo, d)
        m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\.?[\s\-/]+(?:de\s+)?([A-Za-zÀ-ÿ]+)\.?[\s\-/,]+(?:de\s+)?(\d{4})\b", v, I)
        if m and _month(m.group(2)):
            return date(int(m.group(3)), _month(m.group(2)), int(m.group(1)))
        m = re.search(r"\b([A-Za-zÀ-ÿ]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", v, I)
        if m and _month(m.group(1)):
            return date(int(m.group(3)), _month(m.group(1)), int(m.group(2)))
    except ValueError:
        return None
    return None


def currency_hints(text: str, symbol_map: dict | None = None) -> Counter:
    symbol_map = symbol_map or DEFAULT_SYMBOL_MAP
    hints: Counter = Counter()
    for ch in text:
        if ch in symbol_map:
            hints[symbol_map[ch]] += 1
    for code in re.findall(r"\b([A-Z]{3})\b", text):
        if code in CURRENCY_CODES:
            hints[code] += 1
    return hints


def _s(value) -> str | None:
    """Values in workflow state are JSON-safe strings (checkpoint friendly)."""
    if value is None:
        return None
    return value.isoformat() if isinstance(value, date) else str(value)


# ---------------------------------------------------------------- line items

def _classify_header(cell: str) -> str | None:
    folded = _fold(cell)
    for field, names in HEADER_CELLS.items():
        if folded in names:
            return field
    return None


def _is_numeric_cell(cell: str) -> bool:
    return parse_amount(cell)[0] is not None


def _pipe_items(lines: list[str], symbol_map: dict) -> list[dict]:
    items: list[dict] = []
    columns: list[str | None] | None = None
    for line in lines:
        if line.count("|") < 2:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        numeric = sum(_is_numeric_cell(c) for c in cells)
        if numeric == 0:
            mapped = [_classify_header(c) for c in cells]
            if sum(m is not None for m in mapped) >= 2:
                columns = mapped
            continue
        if numeric < 2 or len(cells) < 3:
            continue
        cols = columns if columns and len(columns) == len(cells) else _positional_columns(cells)
        row = dict(zip(cols, cells))
        items.append(_make_item(row, line, symbol_map))
    return items


def _positional_columns(cells: list[str]) -> list[str | None]:
    if len(cells) >= 5:
        return ["item_code", "description", "quantity", "unit_price", "line_total"] + [None] * (len(cells) - 5)
    if len(cells) == 4:
        return ["description", "quantity", "unit_price", "line_total"]
    return ["description", "quantity", "line_total"]


def _make_item(row: dict, raw_line: str, symbol_map: dict) -> dict:
    code = (row.get("item_code") or "").strip() or None
    return {
        "item_code": code,
        "description": (row.get("description") or "").strip() or None,
        "quantity": _s(parse_quantity(row["quantity"])) if row.get("quantity") else None,
        "unit_price": _s(parse_amount(row["unit_price"], symbol_map)[0]) if row.get("unit_price") else None,
        "line_total": _s(parse_amount(row["line_total"], symbol_map)[0]) if row.get("line_total") else None,
        "raw_line": raw_line.strip(),
    }


def _header_columns(line: str) -> list[str] | None:
    """The column order printed in a table heading, or None if the line isn't one."""
    columns = list(dict.fromkeys(HEADER_NAMES[name] for name in HEADER_WORD.findall(_fold(line))))
    if "quantity" not in columns or not {"unit_price", "line_total"} & set(columns):
        return None
    if "description" not in columns or "item_code" in columns[columns.index("description"):]:
        # OCR often misreads "Item", so the description's place is assumed; the numbers keep their printed order.
        return ["item_code", "description"] + [c for c in columns if c in ("quantity", "unit_price", "line_total", "tax")]
    return columns


def _split_row(line: str) -> tuple[list[str], list[str]]:
    """Words, then the numbers that end the row ("2 Stk" counts as the number 2)."""
    line = ROW_CURRENCY.sub("", line.replace("|", " "))
    line = re.sub(r"(\d)\s+%", r"\1%", line).rstrip(ROW_NOISE)
    # "164,90 € 1.319,20 €" and "€ 164.90 € 1,319.20" differ only in where the row ends.
    line = re.sub(r"(\d)\s+([$€£₹])", r"\1\2", line) if line[-1:] in SYMBOLS else re.sub(r"([$€£₹])\s+(?=\d)", r"\1", line)
    words, numbers = [w for w in line.split() if w.strip(ROW_NOISE)], []
    if words:
        words[0] = words[0].lstrip(ROW_NOISE)
    while words:
        last = words[-1].strip(ROW_NOISE)
        if len(words) > 1 and last.lower() in UNIT_WORDS and ROW_NUMBER.fullmatch(words[-2].strip(ROW_NOISE)):
            words.pop()
            last = words[-1].strip(ROW_NOISE)
        if not ROW_NUMBER.fullmatch(last):
            break
        numbers.insert(0, last)
        words.pop()
    return words, numbers


def _is_product(quantity: str, price: str, total: str) -> bool:
    count, each, amount = parse_number(quantity), parse_amount(price)[0], parse_amount(total)[0]
    return None not in (count, each, amount) and amount != 0 and abs(count * each - amount) <= Decimal("0.01")


def _row_by_columns(line: str, columns: list[str]) -> dict | None:
    """Reads a row in the order of the table's heading. A row with too few numbers is left out, not guessed."""
    split = columns.index("description")
    before, after = columns[:split], columns[split + 1:]
    words, numbers = _split_row(line)
    if "line_total" not in after and len(numbers) == len(after) + 1:
        # A wrapped heading can hide the total's name; the arithmetic shows that the last number is one.
        named = dict(zip(after, numbers))
        if _is_product(named.get("quantity", ""), named.get("unit_price", ""), numbers[-1]):
            after = [*after, "line_total"]
    if len(numbers) < len(after):
        return None
    extra = len(numbers) - len(after)  # numbers that belong to the description, such as a size
    words, numbers = words + numbers[:extra], numbers[extra:]
    row = dict(zip(after, numbers))
    if any("%" in value for column, value in row.items() if column != "tax"):
        return None
    for column in before:
        if len(words) > 1 and (ROW_NUMBER if column == "quantity" else ROW_CODE).fullmatch(words[0]):
            row[column] = words.pop(0)
        elif column == "quantity":
            return None
    row["description"] = " ".join(words).strip(ROW_NOISE)
    return row if re.search(r"[A-Za-zÀ-ÿ]", row["description"]) else None


def _row_by_arithmetic(line: str) -> dict | None:
    """Reads a row whose table heading is unreadable, only when quantity x price = total leaves one reading."""
    words, numbers = _split_row(line)
    if len(numbers) < 2 or not words:
        return None
    if ROW_NUMBER.fullmatch(words[0]):
        quantity, price, words = words[0], numbers[-2], words[1:]
    elif len(numbers) >= 3 and (numbers[-3][0] in SYMBOLS) != (numbers[-2][0] in SYMBOLS):
        price, quantity = sorted(numbers[-3:-1], key=lambda n: n[0] not in SYMBOLS)
    else:
        return None
    if not _is_product(quantity, price, numbers[-1]):
        return None
    row = {"quantity": quantity, "unit_price": price, "line_total": numbers[-1]}
    if len(words) > 1 and re.fullmatch(r"\d{4,}", words[0]):
        row["item_code"] = words.pop(0)
    row["description"] = " ".join(words).strip(ROW_NOISE)
    return row if re.search(r"[A-Za-zÀ-ÿ]{2}", row["description"]) else None


def _whitespace_items(lines: list[str], symbol_map: dict) -> list[dict]:
    """Column tables without separators (typical OCR output)."""
    start, columns = next(((i, c) for i, ln in enumerate(lines) if (c := _header_columns(ln))), (-1, None))
    items: list[dict] = []
    for line in lines[start + 1:]:
        if any(rule.match(line) for name, rule in FIELD_RULES if name in ("subtotal_amount", "tax", "total_amount")):
            if columns:
                break
            continue
        if len(line) > MAX_ROW_CHARS:
            continue
        row = _row_by_columns(line, columns) if columns else _row_by_arithmetic(line)
        if row:
            items.append(_make_item(row, line, symbol_map))
    return items


def _key_value_item(lines: list[str], symbol_map: dict) -> tuple[dict | None, set[int]]:
    found: dict[str, str] = {}
    used: set[int] = set()
    for idx, line in enumerate(lines):
        for field, rule in KV_ITEM_RULES.items():
            m = rule.match(line)
            if m and field not in found:
                found[field] = m.group("v")
                used.add(idx)
                break
    if not {"description", "quantity", "unit_price"} <= found.keys():
        return None, set()
    item = _make_item(found, "; ".join(lines[i] for i in sorted(used)), symbol_map)
    return item, used


# ---------------------------------------------------------------- invoice

def _split_labels(line: str) -> list[str]:
    """Cuts a line that holds several labelled values into one piece per label."""
    if line.count("|") >= 2:  # a table row
        return [line]
    cuts = [m.start() for m in LABEL_START.finditer(line) if m.start() and not QUALIFIED.search(line[:m.start()])]
    return [piece for a, b in zip([0, *cuts], [*cuts, None]) if (piece := line[a:b].strip())]


def _unstack(lines: list[str]) -> list[str]:
    """Puts each label of a stacked row in front of its value. Left as printed unless every value fits its label."""
    out = list(lines)
    for idx, line in enumerate(lines[:-1]):
        labels = [m.lastgroup for m in STACKED_LABEL.finditer(line)]
        if len(labels) < 2 or len(set(labels)) < len(labels) or re.search(r"\w", STACKED_LABEL.sub("", line)):
            continue
        shapes = [r"(.*\d)" if label in ("date", "due") else r"([A-Z0-9]\S*)" for label in labels]
        values = re.fullmatch(" ".join(shapes), lines[idx + 1], I)
        if not values or not all(parse_date(v) if label in ("date", "due") else re.search(r"\d", v)
                                 for label, v in zip(labels, values.groups())):
            continue
        names = {"number": "Invoice Number", "date": "Invoice Date", "po": "PO Number", "due": "Due Date"}
        out[idx] = ""
        out[idx + 1] = "\n".join(f"{names[label]}: {v}" for label, v in zip(labels, values.groups()))
    return [piece for line in out for piece in line.split("\n")]


def _find_vendor(lines: list[str], consumed: set[int]) -> tuple[int, str] | None:
    """The name under a "Seller" label, else the letterhead: the first line that reads like a name, above the table."""
    for idx, line in enumerate(lines):
        m = SELLER_LABEL.match(line)
        if not m:
            continue
        for offset, text in enumerate([m.group("v") or "", *lines[idx + 1: idx + 5]]):
            text = re.sub(r"^name\s*:\s*", "", text, flags=I)
            if BUYER_LABEL.match(text):
                break
            if ":" not in text and "|" not in text and len(re.findall(r"[A-Za-zÀ-ÿ]", text)) >= 3:
                return idx + offset, text
    skip = 0
    for idx, line in enumerate(lines):
        if _header_columns(line):
            break
        buyer = BUYER_LABEL.match(line)
        if buyer:
            skip = 2 if buyer.group("v") else 3  # the buyer's name and address lines
            continue
        if idx in consumed or ":" in line or "|" in line:
            continue
        if skip:
            skip -= 1
            continue
        name = TITLE_WORDS.sub(" ", line).strip(" -–>=.*")
        letters = len(re.findall(r"[A-Za-zÀ-ÿ]", name))
        # A word of four letters: OCR turns logos into short scraps, and a blank name is better than a wrong one.
        if (re.search(r"[A-Za-zÀ-ÿ]{4}", name) and re.match(r"[A-ZÀ-Þ0-9]", name) and letters >= 0.75 * len(name.replace(" ", ""))
                and sum(word[0].islower() for word in name.split()) <= len(name.split()) / 3  # a sentence isn't a name
                and not NOT_A_VENDOR.search(name)):
            # The printed line itself when it holds nothing else, so "S.A." keeps its last dot.
            return idx, re.sub(r"\s+", " ", name) if TITLE_WORDS.search(line) else line.strip(" >=*")
    return None


def parse_invoice(text: str, symbol_map: dict | None = None) -> dict:
    """Returns {"fields": {...}, "line_items": [...], "extras": {...}}; all values are strings or None."""
    number_style = _dot_groups_thousands.set(_uses_decimal_comma(text))
    try:
        return _read_invoice(text, symbol_map)
    finally:
        _dot_groups_thousands.reset(number_style)


def _read_invoice(text: str, symbol_map: dict | None) -> dict:
    symbol_map = symbol_map or DEFAULT_SYMBOL_MAP
    # The field rules backtrack badly on long runs of spaces, so collapse them and cap each line first.
    lines = [re.sub(r"\s+", " ", ln).strip()[:MAX_LINE_CHARS] for ln in text.splitlines()]
    lines = _unstack(lines)
    lines = [piece for ln in lines if ln and not re.fullmatch(r"[-=_*\s]+", ln) for piece in _split_labels(ln)]

    fields: dict = {k: None for k in ("invoice_number", "invoice_date", "vendor_name", "po_number", "currency",
                                      "subtotal_amount", "tax_rate_pct", "tax_amount", "total_amount")}
    extras: dict = {}
    consumed: set[int] = set()
    total_candidates: list[tuple[int, int, Decimal, str | None]] = []  # (priority, index, amount, currency)
    amount_currencies: list[str] = []

    for idx, line in enumerate(lines):
        if "|" in line:
            continue
        title = TITLE_WITH_NUMBER.match(line)
        if title and fields["invoice_number"] is None and re.search(r"\d", title.group("number")):
            fields["invoice_number"] = title.group("number")
            fields["invoice_date"] = fields["invoice_date"] or _s(parse_date(title.group("date")))
            consumed.add(idx)
            continue
        for name, rule in FIELD_RULES:
            m = rule.match(line)
            if not m:
                continue
            value = m.group("v").strip()
            if name == "invoice_date":
                parsed = parse_date(value)
                if parsed and fields["invoice_date"] is None:
                    fields["invoice_date"] = parsed.isoformat()
                    consumed.add(idx)
                    break
            elif name in ("invoice_number", "po_number"):
                if re.search(r"\d", value) and fields[name] is None:
                    fields[name] = value.upper() if name == "po_number" else value
                    consumed.add(idx)
                    break
            elif name == "subtotal_amount":
                amount, cur = parse_amount(value, symbol_map)
                if amount is not None:
                    fields["subtotal_amount"] = _s(amount)
                    if cur:
                        amount_currencies.append(cur)
                    consumed.add(idx)
                    break
            elif name == "tax":
                amount, cur = parse_amount(value, symbol_map)
                if amount is not None:
                    fields["tax_amount"] = _s(amount)
                    if m.group("rate"):
                        fields["tax_rate_pct"] = _s(parse_number(m.group("rate")))
                    if cur:
                        amount_currencies.append(cur)
                    consumed.add(idx)
                    break
            elif name == "total_amount":
                amount, cur = parse_amount(value, symbol_map)
                if amount is not None:
                    priority = TOTAL_PRIORITY.get(re.sub(r"[\s_]+", " ", _fold(m.group("label"))), 2)
                    total_candidates.append((priority, idx, amount, cur))
                    consumed.add(idx)
                    break

    if total_candidates:
        _, _, amount, cur = max(total_candidates, key=lambda c: (c[0], c[1]))
        fields["total_amount"] = _s(amount)
        if cur:
            amount_currencies.insert(0, cur)

    if fields["po_number"] is None:
        m = PO_PATTERN.search(text)
        if m:
            fields["po_number"] = f"PO-{m.group(1)}"
            extras["po_number_source"] = "pattern match in text (no PO label)"

    # Currency: only from symbols/codes actually printed. Prefer the total's.
    if amount_currencies:
        fields["currency"] = amount_currencies[0]
    else:
        hints = currency_hints(text, symbol_map)
        if hints:
            fields["currency"] = hints.most_common(1)[0][0]
            if len(hints) > 1:
                extras["currency_hints"] = dict(hints)

    vendor = _find_vendor(lines, consumed)
    if vendor:
        idx, fields["vendor_name"] = vendor
        consumed.add(idx)
        address = []
        for follow in lines[idx + 1: idx + 4]:
            if ":" in follow or "|" in follow or any(r.match(follow) for _, r in FIELD_RULES):
                break
            address.append(follow)
        if address:
            extras["vendor_address"] = ", ".join(address)

    # Line items: pipe table, else whitespace table, else key/value single item.
    items = _pipe_items(lines, symbol_map)
    if not items:
        items = _whitespace_items(lines, symbol_map)
    if not items:
        item, used = _key_value_item(lines, symbol_map)
        if item:
            consumed |= used
            if item["line_total"] is None and fields["subtotal_amount"] is not None:
                item["line_total"] = fields["subtotal_amount"]
                extras["derived_fields"] = ["line_items[1].line_total taken from subtotal (single-item invoice)"]
            items = [item]
    for number, item in enumerate(items, start=1):
        item["line_number"] = number

    # Every other "Label: value" line is kept as a variable extra.
    other = {}
    for idx, line in enumerate(lines):
        if idx in consumed or "|" in line:
            continue
        m = GENERIC_LABEL.match(line)
        if m:
            other[m.group("k").strip()] = m.group("v").strip()
    if other:
        extras["other_labeled_fields"] = other

    return {"fields": fields, "line_items": items, "extras": extras}
