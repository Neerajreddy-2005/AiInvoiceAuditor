"""Runs the invoices of decision_cases.py through the whole workflow and scores the decisions.

    python decision_score.py run <folder> <dev|holdout> [part/parts]     inside the agent image, see README.md
    python decision_score.py report <folder> <dev|holdout> [-v]

Real: file parsing, OCR, language detection, every check and the recommendation. Replaced, as in tests/test_pipeline.py:
the database, the ERP (each case brings its own order) and Gemini, which answers that it found nothing. That can't hide
a wrong approval: a value, match or translation that comes from the AI always sends the invoice to a person.
"""
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

SHOWN = {"number": "invoice_number", "date": "invoice_date", "po": "po_number", "vendor": "vendor_name", "currency": "currency",
         "rate": "tax_rate_pct", "net": "subtotal_amount", "tax": "tax_amount", "gross": "total_amount"}


class CaseERP:
    def __init__(self, order):
        self.order = order

    def get_po(self, number):
        o = self.order
        return {"po_number": number, "vendor_id": "V", "currency": o["currency"], "line_items": o["lines"]} if number == o["number"] else None

    def get_vendor(self, vendor_id):
        return {"vendor_id": vendor_id, "vendor_name": self.order["vendor"], "currency": self.order["currency"]}

    def get_sku(self, code):
        return {"item_code": code, "gst_rate": self.order["rate"]}


def run(folder, split, part, parts):
    from app import llm
    from tests.test_pipeline import Pipeline

    pipeline = Pipeline("run_file")
    pipeline.setUp()  # puts the stand-ins in place
    todo = [c for c in json.loads((folder / "cases.json").read_text(encoding="utf-8")) if c["split"] == split][part::parts]
    with (folder / "results" / f"{split}-{part}.jsonl").open("w", encoding="utf-8") as out:
        for case in todo:
            pipeline.erp = CaseERP(case["order"])
            if case.get("before"):
                pipeline.run_file(case["before"], folder=folder / "files")
            calls, start = llm.complete.call_count, time.perf_counter()
            invoice_id = pipeline.run_file(case["file"], "image" if case["scan"] else "pdf", folder / "files")
            seconds, row = time.perf_counter() - start, pipeline.repo.rows[invoice_id]
            found = pipeline.repo.latest_run(invoice_id)["discrepancies"]
            out.write(json.dumps({
                "id": case["id"], "decision": row["recommendation"], "seconds": round(seconds, 2), "ai_calls": llm.complete.call_count - calls,
                "blocking": sorted({f"{d['check_type']}/{d['field_name']}" for d in found if d["action"] != "info"}),
                "messages": [d["message"] for d in found if d["action"] != "info"],
                "read": {k: row.get(v) for k, v in SHOWN.items()},
                "lines": [{k: i.get(k) for k in ("quantity", "unit_price", "line_total")} for i in row["line_items"]]}, default=str) + "\n")
    pipeline.doCleanups()


def report(folder, split, verbose):
    from score import same

    cases = {c["id"]: c for c in json.loads((folder / "cases.json").read_text(encoding="utf-8")) if c["split"] == split}
    results = [json.loads(line) for f in sorted((folder / "results").glob(f"{split}-*.jsonl")) for line in f.read_text(encoding="utf-8").splitlines()]
    assert sorted(r["id"] for r in results) == sorted(cases), "run every part first"
    decisions, by_problem, fields, lines = Counter(), defaultdict(Counter), Counter(), Counter()
    for r in results:
        c, wrong = cases[r["id"]], []
        problem = c["problem"] or "none"
        decisions["right" if problem == "none" else "problem", r["decision"]] += 1
        by_problem[problem][r["decision"]] += 1
        by_problem[problem]["noticed"] += bool(set(r["blocking"]) & set(c["expected_checks"]))
        for k, name in SHOWN.items():
            want = c["printed"][k]
            if want is not None:
                ok = r["read"][k] is not None and same(name, r["read"][k], want)
                fields["right" if ok else "missing" if r["read"][k] is None else "wrong"] += 1
                wrong += [] if ok else [f"{k}: read {r['read'][k]!r}, printed {want!r}"]
        pool = list(r["lines"])
        for l in c["printed"]["lines"]:
            hit = next((g for g in pool if all(g[a] is not None and same("quantity", g[a], l[b])
                        for a, b in (("quantity", "qty"), ("unit_price", "price"), ("line_total", "total")))), None)
            lines["right" if hit else "missed"] += 1
            pool.remove(hit) if hit else None
        lines["extra"] += len(pool)
        surprise = r["decision"] != "approve" if problem == "none" else not set(r["blocking"]) & set(c["expected_checks"]) or r["decision"] == "approve"
        if verbose and split == "dev" and (surprise or wrong):
            print(r["id"], f"layout {c['layout']}", "scan" if c["scan"] else "", problem, "->", r["decision"], "|", "; ".join(wrong), "|", r["messages"][:3])
    good, bad = (sum(v for (kind, _), v in decisions.items() if kind == k) for k in ("right", "problem"))
    noticed = sum(v["noticed"] for v in by_problem.values())
    seconds = {s: sorted(r["seconds"] for r in results if cases[r["id"]]["scan"] == s) for s in (False, True)}
    print(f"{split}: {len(results)} invoices, {len({c['layout'] for c in cases.values()})} layouts")
    print(f"  invoices with a problem that were approved: {decisions['problem', 'approve']}/{bad}")
    print(f"  problems noticed by the check meant for them: {noticed}/{bad}")
    print(f"  right invoices approved: {decisions['right', 'approve']}/{good}, sent to a person: {decisions['right', 'review']}, rejected: {decisions['right', 'reject']}")
    print(f"  sent to a person, all invoices: {decisions['right', 'review'] + decisions['problem', 'review']}/{len(results)}")
    print(f"  header fields read: {dict(fields)}   lines read: {dict(lines)}")
    for scan, s in seconds.items():
        print(f"  {'scan' if scan else 'PDF'}: {len(s)} files, median {s[len(s) // 2]:.1f} s, slowest {s[-1]:.1f} s")
    print(f"  AI calls per invoice: {sum(r['ai_calls'] for r in results) / len(results):.2f}")
    for name, v in by_problem.items():
        print(f"    {name:20} approve {v['approve']:2}  review {v['review']:2}  reject {v['reject']:2}" + ("" if name == "none" else f"  noticed {v['noticed']}"))


if __name__ == "__main__":
    folder, split = Path(sys.argv[2]), sys.argv[3]
    if sys.argv[1] == "run":
        (folder / "results").mkdir(exist_ok=True)
        run(folder, split, *(int(x) for x in (sys.argv[4] if len(sys.argv) > 4 else "0/1").split("/")))
    else:
        report(folder, split, "-v" in sys.argv)
