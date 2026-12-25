"""Fallback router used when the router model is unavailable (Gemini down, over its daily limit,
throttled or not permitted): obvious count / list / total questions still go
to the fixed SQL templates instead of failing. Open-ended questions return
{} and go to RAG as before. A question with a word it doesn't know (a vendor,
a date, "not") is "unsure": answering without that part would be wrong.
"""
import re

_INVOICE_NO = re.compile(r"\b[A-Z]{2,4}-\d{3,}[\w-]*\b")
UNSURE = {"route": "unsure"}
_STATUS = {"reject": ("recommendation", "reject"), "rejected": ("recommendation", "reject"),
           "review": ("recommendation", "review"), "approve": ("recommendation", "approve"),
           "approved": ("recommendation", "approve"), "failed": ("processing_status", "failed")}
_KNOWN = set("how many what what's which is are was were there have has been the a an of all in for do we me please "
             "invoice invoices total sum count number list show need needs".split())
_ALSO_KNOWN = {"sum_totals": {"amount", "value", "invoiced", "billed", "per", "by", "each", "currency"},
               "invoice_discrepancies": {"discrepancy", "discrepancies", "mismatch", "mismatches", "issue", "issues",
                                         "problem", "problems", "found", "on", "with"}}


def keyword_route(question: str) -> dict:
    q = question.lower()
    if re.search(r"\bwhy\b|\bexplain\b|\bdescribe\b|\bwhat does\b", q):
        return {}
    number = _INVOICE_NO.search(question)
    if number and re.search(r"discrepanc|mismatch|issue|problem", q):
        intent = "invoice_discrepancies"
        q = q.replace(number.group(0).lower(), " ", 1)
    elif re.search(r"\bhow many\b|\bcount\b|\bnumber of\b", q):
        intent = "count_invoices"
    elif re.search(r"\btotal\b|\bsum\b", q):
        intent = "sum_totals"
    elif re.search(r"\blist\b|\bshow\b|\bwhich\b", q):
        intent = "list_invoices"
    else:
        return {}
    words = set(re.findall(r"[^\s?.,!:;\"]+", q))
    status = words & _STATUS.keys()
    known = _KNOWN | status | _ALSO_KNOWN.get(intent, set()) | ({"to", "process"} if "failed" in status else set())
    if words - known or len(status) > 1 or (status and intent == "invoice_discrepancies"):
        return UNSURE
    filters = {"invoice_number": number.group(0)} if intent == "invoice_discrepancies" else dict(_STATUS[s] for s in status)
    return {"route": "sql", "intent": intent, "filters": filters}
