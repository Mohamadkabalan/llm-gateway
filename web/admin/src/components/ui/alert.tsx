import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

export function Alert({ tone = "bad", children }: { tone?: "bad" | "ok" | "warn"; children: ReactNode }) {
  const styles = {
    bad: "border-bad/40 bg-bad/10 text-bad",
    ok: "border-ok/40 bg-ok/10 text-ok",
    warn: "border-warn/40 bg-warn/10 text-warn",
  };
  return (
    <div role={tone === "bad" ? "alert" : "status"} className={cn("rounded-md border px-3 py-2 text-sm", styles[tone])}>
      {children}
    </div>
  );
}
