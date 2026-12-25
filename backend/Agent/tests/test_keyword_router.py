"""Tests for the keyword fallback router. No network, database or Gemini.

Run inside the agent image, from the repository root:
  docker run --rm --network none -v "$PWD/backend/Agent/tests:/app/tests:ro" \
    -v "$PWD/backend/configs:/app/configs:ro" -v "$PWD/data/incoming:/data/incoming:ro" \
    aiinvoiceauditor/agent:1.0 python -m unittest tests.test_keyword_router -v
"""
import unittest
from unittest import mock

from app import llm
from app.rag import graph
from app.rag.keyword_router import keyword_route


def sql(intent, **filters):
    return {"route": "sql", "intent": intent, "filters": filters}


class KeywordRouter(unittest.TestCase):
    def test_obvious_questions_go_to_the_sql_templates(self):
        cases = [("How many invoices were rejected?", sql("count_invoices", recommendation="reject")),
                 ("What is the total of approved invoices?", sql("sum_totals", recommendation="approve")),
                 ("Total invoiced per currency", sql("sum_totals")),
                 ("How many invoices failed to process?", sql("count_invoices", processing_status="failed")),
                 ("What problems were found on TOS-3107?", sql("invoice_discrepancies", invoice_number="TOS-3107")),
                 ("List failed invoices", sql("list_invoices", processing_status="failed")),
                 ("Show discrepancies for TOS-3107", sql("invoice_discrepancies", invoice_number="TOS-3107"))]
        for question, expected in cases:
            with self.subTest(question):
                self.assertEqual(keyword_route(question), expected)

    def test_open_ended_questions_go_to_rag(self):
        self.assertEqual(keyword_route("Why was this invoice flagged?"), {})

    def test_a_question_with_a_part_it_does_not_understand_is_not_answered(self):
        for question in ("How many invoices are in euros?", "Total of € invoices", "How many invoices came from Cedar Ridge?",
                         "List invoices dated after 15 October 2026", "How many invoices were not approved?", "Show unapproved invoices",
                         "How many invoices per vendor?", "Total of rejected and approved invoices", "How many invoices have been reviewed?",
                         "List the discrepancies on TOS-3107 and NG-5520", "How many invoices have discrepancies?"):
            with self.subTest(question):
                self.assertEqual(keyword_route(question), {"route": "unsure"})

    def test_the_answer_says_so_and_does_not_query_anything(self):
        with mock.patch.object(llm, "complete_json", side_effect=llm.LLMError("down")), \
                mock.patch.object(graph.repo, "structured_query") as database, mock.patch.object(graph.mcp_client, "call") as search:
            final = graph.build_graph().invoke({"question": "How many invoices are in euros?"})["final"]
        self.assertFalse(final["passed"])
        self.assertIn("can't answer this reliably", final["answer"])
        database.assert_not_called()
        search.assert_not_called()


if __name__ == "__main__":
    unittest.main()
