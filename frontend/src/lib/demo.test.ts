import assert from "node:assert/strict";
import { test } from "node:test";
import type { Answer, InvoiceDetail, InvoiceRow } from "./types";

const stored = new Map<string, string>();
Object.assign(globalThis, {
  localStorage: {
    getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => stored.set(key, value),
    removeItem: (key: string) => stored.delete(key),
  },
});
const { demoApi, isDemo, startDemo, stopDemo } = await import("./demo.ts" as string) as typeof import("./demo");

test("every recorded invoice opens, with its report", async () => {
  startDemo();
  const rows = await demoApi<InvoiceRow[]>("/invoices");
  assert.equal(rows.length, 10);
  for (const row of rows) {
    const detail = await demoApi<InvoiceDetail>(`/invoices/${row.invoice_id}`);
    assert.equal(detail.invoice.file_name, row.file_name);
    assert.equal(row.decided, false);
    await demoApi(`/invoices/${row.invoice_id}/runs/${detail.latest_run_id}/report`);
  }
});

test("a decision shows on both pages, the newest one counts, and leaving the demo clears it", async () => {
  startDemo();
  const [{ invoice_id: id }] = await demoApi<InvoiceRow[]>("/invoices");
  await demoApi(`/invoices/${id}/feedback`, { feedback_type: "decision", corrected_value: "reject", comment: null });
  await demoApi(`/invoices/${id}/feedback`, { feedback_type: "decision", corrected_value: "approve", comment: "ok" });
  const row = (await demoApi<InvoiceRow[]>("/invoices")).find((r) => r.invoice_id === id)!;
  assert.deepEqual([row.decided, row.decision], [true, "approve"]);
  const { feedback, runs } = await demoApi<InvoiceDetail>(`/invoices/${id}`);
  assert.deepEqual(feedback.map((f) => f.corrected_value), ["approve", "reject"]);
  assert.ok(new Date(feedback[0].corrected_at) >= new Date(runs[0].completed_at!));
  stopDemo();
  assert.equal(isDemo(), false);
  assert.equal(stored.size, 0);
});

test("the example questions are answered; anything else is refused with a reason", async () => {
  startDemo();
  const { readFileSync } = await import("node:fs");
  const page = readFileSync(new URL("../pages/Ask.tsx", import.meta.url), "utf8");
  const examples: string[] = JSON.parse(page.match(/EXAMPLES = (\[.*?\]);/)![1]);
  for (const question of examples) assert.ok((await demoApi<Answer>("/query", { question, invoice_id: null })).answer);
  await assert.rejects(demoApi("/query", { question: "Something else?", invoice_id: null }), /example questions/);
  await assert.rejects(demoApi("/query", { question: examples[0], invoice_id: "x" }), /example questions/);
  await assert.rejects(demoApi("/process/scan", {}), /live system/);
  await assert.rejects(demoApi("/invoices/nope"), /isn't part of the demo/);
  await assert.rejects(demoApi("/constructor"), /isn't part of the demo/);
});
