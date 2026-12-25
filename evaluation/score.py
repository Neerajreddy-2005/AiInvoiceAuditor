"""Scores the reader on cached invoice text: python score.py <cache.json> <dev|holdout> [-v]
The holdout is chosen by a hash of the supplier (ZUGFeRD) or template (FATURA), never by looking at results.
Holdout runs print totals only, so its failures can't guide any tuning."""
import hashlib, json, re, sys, unicodedata
from collections import Counter
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from app.parsing import parse_invoice

AMOUNTS = {"subtotal_amount", "tax_rate_pct", "tax_amount", "total_amount", "quantity", "unit_price", "line_total"}
def group(r): return r.get("group") or re.sub(r"\W+", "", r["fields"]["vendor_name"] or "").lower()
def held(r): return int(hashlib.sha256(group(r).encode()).hexdigest(), 16) % 10 < 4
def norm(v):
    v = unicodedata.normalize("NFKD", str(v)); v = "".join(c for c in v if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", "", v).lower()
def same(name, got, want):
    if name in AMOUNTS:
        try: return abs(Decimal(got) - Decimal(want)) < Decimal("0.005")
        except InvalidOperation: return False
    if name in ("vendor_name", "description"):
        return SequenceMatcher(None, norm(got), norm(want)).ratio() >= 0.85
    return norm(got) == norm(want)
def printed(name, want, text):
    """An answer that isn't printed on the page can't be read from it, so it isn't counted."""
    if name in AMOUNTS:
        try: d = Decimal(want)
        except InvalidOperation: return False
        digits = re.sub(r"[.,' \u00a0]", "", text)
        return any(re.sub(r"\D", "", s) in digits for s in (f"{d:.2f}", f"{d.normalize():f}"))
    if name in ("invoice_date", "currency"): return True
    return norm(want) in norm(text)

if __name__ == "__main__":
    rows = [r for r in json.load(open(sys.argv[1], encoding="utf-8")) if held(r) == (sys.argv[2] == "holdout")]
    verbose = "-v" in sys.argv and sys.argv[2] == "dev"
    tally, lines, whole = Counter(), Counter(), 0
    for r in rows:
        got = parse_invoice(r["text"]); bad = []
        for k, want in r["fields"].items():
            if want is None or not printed(k, want, r["text"]): continue
            g = got["fields"].get(k)
            res = "missing" if g is None else "right" if same(k, g, want) else "wrong"
            tally[k, res] += 1
            if res != "right": bad.append(f"{k}: got {g!r}, want {' '.join(want.split())!r}")
        whole += not bad
        wanted = [w for w in r["line_items"] if w.get("line_total") and printed("line_total", w["line_total"], r["text"])]
        pool = list(got["line_items"])
        for w in wanted:
            hit = next((g for g in pool if all(g.get(k) is not None and same(k, g[k], w[k])
                        for k in ("quantity", "unit_price", "line_total") if w.get(k))), None)
            if hit: pool.remove(hit)
            lines["right" if hit else "missed"] += 1
        lines["extra"] += len(pool)
        if verbose: print(r["file"][-60:], f"lines {len(got['line_items'])}/{len(wanted)}", "|", "; ".join(bad))
    print(f"{sys.argv[2]}: {len(rows)} invoices, {len({group(r) for r in rows})} suppliers/templates")
    right = total = 0
    for k in dict.fromkeys(k for k, _ in tally):
        a, w, m = (tally[k, s] for s in ("right", "wrong", "missing")); right += a; total += a + w + m
        print(f"  {k:16} {a:4}/{a+w+m:<4} {100*a/(a+w+m):5.1f}%  wrong {w}  missing {m}")
    print(f"  ALL FIELDS       {right:4}/{total:<4} {100*right/total:5.1f}%   invoices with every field right: {whole}/{len(rows)}")
    print("  LINES", dict(lines))
