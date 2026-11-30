"use client";

import { useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Empty, Table, Td, Th } from "@/components/ui/table";
import { api, unwrap } from "@/lib/api/browser";
import { dateTime } from "@/lib/format";

export function Breakers() {
  const { data, error, isPending } = useQuery({
    queryKey: ["breakers"],
    queryFn: () => unwrap(api.GET("/admin/api/routing/breakers")),
    refetchInterval: 5_000,
  });
  if (isPending) return <Empty>Loading…</Empty>;
  if (error) return <Empty>Could not load breaker states: {error.message}</Empty>;
  return (
    <Table>
      <thead>
        <tr>
          <Th>Model</Th>
          <Th>State</Th>
          <Th>Open until</Th>
          <Th>Cooldown</Th>
        </tr>
      </thead>
      <tbody>
        {data.map((b) => (
          <tr key={b.model} data-testid={`breaker-${b.model}`}>
            <Td className="font-medium">{b.model}</Td>
            <Td>
              <Badge tone={b.state === "open" ? "bad" : b.state === "half_open" ? "warn" : "ok"}>
                {b.state.replace("_", "-")}
              </Badge>
            </Td>
            <Td className="text-muted">{b.open_until ? dateTime(b.open_until) : "—"}</Td>
            <Td className="text-muted">{b.cooldown_s ? `${b.cooldown_s}s` : "—"}</Td>
          </tr>
        ))}
      </tbody>
    </Table>
  );
}

export function ReloadButton() {
  const router = useRouter();
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function reload() {
    setBusy(true);
    try {
      const result = await unwrap(api.POST("/admin/api/routing/reload"));
      setMessage(`Asked ${result.replicas_notified} replica${result.replicas_notified === 1 ? "" : "s"} to reload.`);
      setTimeout(() => router.refresh(), 1_500);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Reload failed.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="flex items-center gap-3">
      {message ? <span role="status" className="text-sm text-muted">{message}</span> : null}
      <Button variant="secondary" onClick={reload} disabled={busy}>
        Reload config
      </Button>
    </div>
  );
}
