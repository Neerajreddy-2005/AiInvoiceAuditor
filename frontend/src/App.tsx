import type { Session } from "@supabase/supabase-js";
import { useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { Shell } from "./components/Shell";
import { DEMO_VISITOR, isDemo, startDemo, stopDemo } from "./lib/demo";
import { supabase } from "./lib/supabase";
import { Invoices } from "./pages/Invoices";
import { SignIn } from "./pages/SignIn";

const Review = lazy(() => import("./pages/Review"));
const Ask = lazy(() => import("./pages/Ask"));
const Log = lazy(() => import("./pages/Log"));

export function App() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [demo, setDemo] = useState(isDemo);
  const queries = useQueryClient();

  const leaveDemo = useCallback(() => {
    stopDemo();
    queries.clear();
    setDemo(false);
  }, [queries]);

  useEffect(() => {
    function accept(next: Session | null) {
      if (next && isDemo()) leaveDemo(); // a signed-in reviewer must never see recorded results
      setSession(next);
    }
    supabase.auth.getSession().then(({ data }) => accept(data.session));
    const { data } = supabase.auth.onAuthStateChange((event, next) => {
      accept(next);
      if (event === "SIGNED_OUT") queries.clear();
    });
    return () => data.subscription.unsubscribe();
  }, [queries, leaveDemo]);

  if (session === undefined) return null;
  if (session === null && !demo) return <SignIn onDemo={() => { startDemo(); setDemo(true); }} />;

  const reviewer = session ? session.user.email ?? "" : DEMO_VISITOR;
  return (
    <Shell email={reviewer} onLeaveDemo={session ? undefined : leaveDemo}>
      <Suspense fallback={<div className="skeleton-page" aria-busy="true" />}>
        <Routes>
          <Route path="/" element={<Invoices />} />
          <Route path="/invoices/:id" element={<Review reviewer={reviewer} />} />
          <Route path="/ask" element={<Ask />} />
          <Route path="/log" element={<Log />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Suspense>
    </Shell>
  );
}
