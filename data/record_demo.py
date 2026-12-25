"""Records what the running system answers, for the site's no-login demo.

Start the stack with only the sample invoices processed, then from the repository root:
    docker compose exec -T agent python - < data/record_demo.py > frontend/src/demo/recording.json
It only reads, apart from the four questions, which go to Gemini as usual.
"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor

from fastapi.encoders import jsonable_encoder

from app import cache, db, main, repository as repo
from app.rag.graph import answer_query
from app.settings import settings

# The example questions on the Ask page (frontend/src/pages/Ask.tsx).
QUESTIONS = ["Why was TOS-3107 flagged?", "How many invoices were rejected?",
             "What did Brückner Werkzeuge invoice?", "Total invoiced per currency"]

db.init()
cache.init(settings().redis_url)
invoices = repo.list_invoices()
details = {str(i["invoice_id"]): repo.invoice_detail(str(i["invoice_id"])) for i in invoices}
if any(d["feedback"] for d in details.values()):
    sys.exit("Some invoices have a reviewer's decisions, which would publish their email address.")
with ThreadPoolExecutor(len(QUESTIONS)) as pool:
    answers = dict(zip(QUESTIONS, pool.map(answer_query, QUESTIONS)))
recording = {
    "/invoices": invoices,
    **{f"/invoices/{key}": detail for key, detail in details.items()},
    **{f"/invoices/{key}/runs/{d['latest_run_id']}/report": repo.run_report(key, d["latest_run_id"])
       for key, d in details.items()},
    "/agents": main.agents(),
    "/system/health": main.system_health(),
    "questions": {q: {**a, "cached": False} for q, a in answers.items()},
}
json.dump(jsonable_encoder(recording), sys.stdout, ensure_ascii=False, indent=1)
db.close()
