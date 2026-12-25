import type { Answer, Feedback, InvoiceDetail, InvoiceRow, Verdict } from "./types";

// The no-login demo: answers recorded from the real system (data/record_demo.py), so it works without
// the backend. A visitor's decisions stay in their own browser.

const KEY = "demo";
export const DEMO_VISITOR = "Demo visitor";

type Recording = { "/invoices": InvoiceRow[]; questions: Record<string, Answer> } & Record<string, unknown>;
type Decisions = Record<string, Feedback[]>; // newest first, as the API returns them

let decisions: Decisions | null = read(); // null: the demo is off

function read(): Decisions | null {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) ?? "null");
    return saved && typeof saved === "object" ? saved : null;
  } catch {
    return null;
  }
}

function save(next: Decisions | null) {
  decisions = next;
  try {
    if (next) localStorage.setItem(KEY, JSON.stringify(next));
    else {
      localStorage.removeItem(KEY);
      localStorage.removeItem("recent-vendors"); // the demo's vendors aren't in the live system
    }
  } catch {
    // Private windows can refuse storage; the demo still works until the page is reloaded.
  }
}

export const isDemo = () => decisions !== null;
export const startDemo = () => save({});
export const stopDemo = () => save(null);

/** Stands in for the API while the demo is on. */
export async function demoApi<T>(path: string, body?: unknown): Promise<T> {
  const { default: json } = await import("../demo/recording.json", { with: { type: "json" } });
  const recording = json as unknown as Recording;
  return (body === undefined ? get(recording, path) : post(recording, path, body as Record<string, unknown>)) as T;
}

function get(recording: Recording, path: string): unknown {
  if (path === "/invoices") {
    return recording["/invoices"].map((row) => {
      const decision = decisions?.[row.invoice_id]?.[0]?.corrected_value as Verdict | undefined;
      return decision ? { ...row, decided: true, decision } : row;
    });
  }
  if (!Object.hasOwn(recording, path)) throw new Error("That isn't part of the demo.");
  const id = path.match(/^\/invoices\/([^/]+)$/)?.[1];
  return id ? { ...(recording[path] as InvoiceDetail), feedback: decisions?.[id] ?? [] } : recording[path];
}

function post(recording: Recording, path: string, body: Record<string, unknown>): unknown {
  if (path === "/query") {
    const asked = String(body.question).trim().toLowerCase();
    const found = Object.entries(recording.questions).find(([question]) => question.toLowerCase() === asked);
    if (found && !body.invoice_id) return found[1];
    throw new Error("The demo only has recorded answers to the example questions, asked across all invoices. The live system answers any question.");
  }
  const id = path.match(/^\/invoices\/([^/]+)\/feedback$/)?.[1];
  if (id && body.feedback_type === "decision") {
    const earlier = decisions?.[id] ?? [];
    const decision: Feedback = {
      id: earlier.length + 1, feedback_type: "decision", field_name: null, line_number: null, original_value: null,
      corrected_value: String(body.corrected_value), comment: (body.comment as string | null) ?? null,
      corrected_by: DEMO_VISITOR, corrected_at: new Date().toISOString(), revalidated: false,
    };
    save({ ...decisions, [id]: [decision, ...earlier] });
    return { id: decision.id };
  }
  throw new Error("The demo shows recorded results, so this needs the live system.");
}
