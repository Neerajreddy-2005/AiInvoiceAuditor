"""Scores the question answering on ask_questions.json. How to run it: README.md in this folder.

    python ask_score.py record                    asks Gemini for every reply not saved yet -> ask_replies.json
    python ask_score.py score [tune|unseen] [-v]  replays the saved replies: no network, no Gemini

Real: routing, the SQL templates on PostgreSQL, chunking, vector search, ranking, scoring, retries and guardrails.
The invoices are the ten synthetic ones, as the live system processed them (frontend/src/demo/recording.json).
A replay fails when a prompt or a ranking changed, because Gemini's old reply no longer belongs to it: record again.
"""
import base64
import json
import logging
import os
import re
import sys
import time
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path
from unittest import mock

gemini_key = os.environ.get("GEMINI_API_KEY", "not-needed-for-a-replay")

import numpy as np
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from qdrant_client import QdrantClient

from app import cache, db, llm, mcp_client
from app.rag import graph, indexing, store
from app.rag.keyword_router import keyword_route
from tests.test_pipeline import in_memory_session  # also fills in the other settings with test values

os.environ["GEMINI_API_KEY"] = gemini_key

HERE = Path(__file__).parent
REPLIES = HERE / "ask_replies.json"
DATABASE = "host=127.0.0.1 user=postgres dbname=postgres"
TODAY = date(2026, 12, 25)  # the router is told today's date, so a replay needs the recorded one
MINIMUM = {"right": 46, "route": 46}  # out of 48, as recorded on 2026-12-25; CI fails below this
NOT_FOUND = re.compile(r"(?:could|can|was|were|is|are|does|do|did)(?: ?n.?t| not) (?:be )?(?:able to )?(?:find|found|determine|contain|mention|state|include|specif|provide|list|available)"
                       r"|no (?:information|mention|record|invoices match)")

replies = json.loads(REPLIES.read_text(encoding="utf-8")) if REPLIES.exists() else {}
used, not_saved = set(), []


def saved_reply(key):
    if key not in replies:
        return None
    used.add(key)
    if key.startswith("emb:"):  # 16-bit numbers keep the file small
        return np.frombuffer(base64.b64decode(replies[key]), np.float16).tolist()
    return replies[key]


def save_reply(key, value, _ttl):
    if key.startswith("emb:"):
        replies[key] = base64.b64encode(np.array(value, np.float16).tobytes()).decode()
    elif key.startswith("llm:"):
        replies[key] = value
    used.add(key)


def patient(call):
    """The free tier allows few calls a minute, so wait and try again."""
    def wrapped(**kwargs):
        for wait in (15, 30, 60, None):
            try:
                return call(**kwargs)
            except Exception as exc:
                if wait is None or not re.search(r"429|503|rate|quota|exhausted|overloaded", str(exc), re.I):
                    raise
                time.sleep(wait)
    return wrapped


def refuse(**_):
    not_saved.append(1)
    raise RuntimeError("this reply isn't saved")


def load_database():
    """The live schema, with the ten recorded invoices in it."""
    recording = json.loads(Path("/recording.json").read_text(encoding="utf-8"))
    with psycopg.connect(DATABASE) as conn:
        if conn.execute("SELECT to_regnamespace('audit')").fetchone()[0]:
            return
        conn.execute("CREATE ROLE anon; CREATE ROLE authenticated")
        conn.execute(Path("/setup.sql").read_text(encoding="utf-8").replace("BEGIN;", "", 1).replace("COMMIT;", "", 1))

        def insert(table, row):
            row = {k: Jsonb(v) if isinstance(v, (dict, list)) else v for k, v in row.items()}
            conn.execute(f"INSERT INTO audit.{table} ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})", list(row.values()))

        for listed in reversed(recording["/invoices"]):
            key = listed["invoice_id"]
            detail = recording[f"/invoices/{key}"]
            insert("invoice_audit", {**detail["invoice"], "file_path": detail["invoice"]["file_name"], "file_checksum": key.replace("-", "") * 2})
            for item in detail["line_items"]:
                insert("invoice_line_items", {**item, "invoice_id": key})
            for run in detail["runs"]:
                report = recording[f"/invoices/{key}/runs/{run['run_id']}/report"]["report_json"]
                insert("validation_runs", {**run, "invoice_id": key, "report_json": report})
            for found in detail["discrepancies"]:
                insert("discrepancies", {"check_type": "recorded", **found, "invoice_id": key, "run_id": detail["latest_run_id"]})


def plain(text):
    """'| EUR | 2 | 3,744.53 |' -> 'eur 2 3744.53', so a table, a sentence and any number style compare the same."""
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).lower()
    text = re.sub(r"(\d)\.(?=\d{3},\d\d\b)", r"\1", text)      # 2.631,33 -> 2631,33
    text = re.sub(r"(\d),(?=\d\d\b(?!,))", r"\1.", text)       # 2631,33 -> 2631.33
    text = re.sub(r"(\d),(?=\d{3}\b)", r"\1", text)
    text = re.sub(r"(\d\.\d*?)0+\b", r"\1", text)
    return " ".join(re.sub(r"(\d)\.(?!\d)", r"\1 ", text.replace("|", " ")).split())


def says(answer, fact):
    return any(re.search(rf"(?<![\w.-]){re.escape(plain(option))}(?![\w-]|\.\d)", plain(answer)) for option in fact.split(" or "))


def grade(q, final):
    """-> (answer right, named the right file or None when that doesn't apply)"""
    answer = final["answer"]
    if q["route"] == "guardrail":
        return final["route"] == "guardrail", None
    if q.get("unknown"):
        return bool(NOT_FOUND.search(plain(answer))), None
    right = all(says(answer, f) for f in q["facts"]) and not any(says(answer, f) for f in q.get("absent", []))
    if not q.get("source"):
        return right, None
    cited = {int(n) for n in re.findall(r"\[(\d+)\]", answer)}
    return right, any(s["ref"] in cited and (s["file_name"] or "").startswith(q["source"]) for s in final["sources"])


def ask_all(questions):
    load_database()
    with psycopg.connect(DATABASE, row_factory=dict_row) as conn:
        ids = [str(r["invoice_id"]) for r in conn.execute("SELECT invoice_id FROM audit.invoice_audit ORDER BY detected_at")]
    for key in ids:
        indexing.index_invoice(key)
    return [graph.answer_query(q["question"]) for q in questions]


def without_router(q):
    """The answer the keyword router leads to when Gemini can't be reached."""
    routed = keyword_route(q["question"])
    if routed.get("route") != "sql":
        return {"route": "unsure", "answer": ""}
    return graph.sql_answer({"question": q["question"], **routed})["final"]


def main(mode, *options):
    logging.disable(logging.ERROR)
    questions = json.loads((HERE / "ask_questions.json").read_text(encoding="utf-8"))
    part = next((o for o in options if o in ("tune", "unseen")), None)
    questions = [q for q in questions if part in (None, q["set"])]
    recording = mode == "record"
    completion, embedding = (patient(llm.litellm.completion), patient(llm.litellm.embedding)) if recording else (refuse, refuse)
    with mock.patch.object(db, "connection", lambda: psycopg.connect(DATABASE, row_factory=dict_row)), \
            mock.patch.object(store, "_client", QdrantClient(":memory:")), \
            mock.patch.object(cache, "get_json", saved_reply), mock.patch.object(cache, "set_json", save_reply), \
            mock.patch.object(cache, "delete", lambda key: replies.pop(key, None)), \
            mock.patch.object(mcp_client, "_open_session", in_memory_session), \
            mock.patch.object(graph, "date", mock.Mock(today=lambda: TODAY)), \
            mock.patch.object(llm.litellm, "completion", completion), mock.patch.object(llm.litellm, "embedding", embedding):
        if recording:
            try:
                before = None
                while before != len(replies):  # a rounded embedding can change a ranking, so repeat until nothing is new
                    before = len(replies)
                    used.clear()
                    ask_all(questions)
                    print(f"{len(replies) - before} new replies", flush=True)
                for key in set(replies) - used:  # replies to prompts that no longer exist
                    del replies[key]
            finally:
                REPLIES.write_text(json.dumps(replies, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
            return
        try:
            finals = ask_all(questions)
            fallback = [without_router(q) for q in questions if q["route"] == "sql"]
        except Exception:  # an MCP tool wraps the error in its own type
            if not not_saved:
                raise

    if not_saved:
        sys.exit(f"{len(not_saved)} Gemini replies aren't saved. A prompt, a question or the ranking changed: run record again.")
    count, asked = Counter(), Counter()
    for q, final in zip(questions, finals):
        right, source = grade(q, final)
        route_ok = final["route"] == q["route"]
        kind = "unknown" if q.get("unknown") else q["route"]
        asked.update([kind, "all"])
        count.update({"route": route_ok, "right": right, kind: right, "attempts": len(final["attempts"]), "low confidence": final["route"] == "rag" and not final["passed"]})
        if source is not None:
            asked["source"] += 1
            count["source"] += source
        if "-v" in options and not (right and route_ok and source is not False):
            print(f"- {q['question']}\n    expected {q['route']} {q.get('facts') or kind}; got {final['route']} "
                  f"{final.get('filters') or ''} source {source}: {final['answer'][:400]!r}")
    print(f"{part or 'all'}: {asked['all']} questions")
    print(f"  right answer: {count['right']}/{asked['all']}   right route: {count['route']}/{asked['all']}")
    for kind, name in (("sql", "database questions"), ("rag", "document questions"), ("unknown", "answer isn't in the data, and it said so"), ("guardrail", "injection attempts refused")):
        print(f"    {name}: {count[kind]}/{asked[kind]}")
    print(f"  cited the right file: {count['source']}/{asked['source']}   shown as low confidence: {count['low confidence']}")
    database = [q for q in questions if q["route"] == "sql"]
    answered = [(q, final) for q, final in zip(database, fallback) if final["route"] == "sql"]
    wrong = [(q, final) for q, final in answered if not grade(q, final)[0]]
    print(f"  database questions when the router model is down: {len(answered) - len(wrong)} right, {len(wrong)} wrong, "
          f"{len(database) - len(answered)} not answered, and it says so")
    for q, final in wrong:
        print(f"- router down: {q['question']} -> {final['answer'][:120]!r}")
    if wrong:
        sys.exit("the keyword router gave a wrong answer")
    if part is None and any(count[k] < least for k, least in MINIMUM.items()):
        sys.exit(f"below the minimum {MINIMUM}")


if __name__ == "__main__":
    main(*sys.argv[1:])
