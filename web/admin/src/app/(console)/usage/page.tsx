import type { Metadata } from "next";
import Link from "next/link";

import { PageHeader } from "@/components/nav";
import { SpendChart } from "@/components/spend-chart";
import { Badge } from "@/components/ui/badge";
import { Card, CardHeader } from "@/components/ui/card";
import { Empty, Table, Td, Th } from "@/components/ui/table";
import { load, serverApi } from "@/lib/api/server";
import { count, dateTime, ms, traceUrl, usd } from "@/lib/format";

import { RequestFilters } from "./filters";

export const metadata: Metadata = { title: "Usage" };

type Search = {
  days?: string;
  by?: string;
  team_id?: string;
  status?: string;
  model?: string;
  cache?: string;
  fallback?: string;
  before?: string;
};

const PERIODS = [7, 30, 90];

export default async function UsagePage({ searchParams }: { searchParams: Promise<Search> }) {
  const search = await searchParams;
  const days = PERIODS.includes(Number(search.days)) ? Number(search.days) : 30;
  const by = search.by === "model" ? "model" : "team";
  const api = await serverApi();
  const [daily, latency, page, teams, ui] = await Promise.all([
    load(api.GET("/admin/api/usage/daily", { params: { query: { days, by } } })),
    load(api.GET("/admin/api/usage/latency", { params: { query: { days: Math.min(days, 30) } } })),
    load(
      api.GET("/admin/api/usage/requests", {
        params: {
          query: {
            team_id: search.team_id || undefined,
            status: search.status || undefined,
            model: search.model || undefined,
            cache: search.cache || undefined,
            fallback: search.fallback === "true" ? true : search.fallback === "false" ? false : undefined,
            before: search.before || undefined,
            limit: 50,
          },
        },
      }),
    ),
    load(api.GET("/admin/api/teams")),
    load(api.GET("/admin/api/ui-config")),
  ]);
  const link = (patch: Partial<Search>) => {
    const next = new URLSearchParams();
    for (const [k, v] of Object.entries({ ...search, ...patch })) if (v) next.set(k, v);
    return `/usage?${next.toString()}`;
  };

  return (
    <>
      <PageHeader title="Usage" description="From the usage ledger: one row per request, priced at the version it ran under." />
      <Card>
        <CardHeader
          title="Daily spend"
          description={`Last ${days} days, by ${by} (UTC days).`}
          action={
            <div className="flex gap-1 text-sm">
              {PERIODS.map((p) => (
                <Link key={p} href={link({ days: String(p), before: undefined })} className={p === days ? "rounded bg-surface-2 px-2 py-1 font-medium" : "px-2 py-1 text-muted hover:text-text"}>
                  {p}d
                </Link>
              ))}
              <span className="mx-1 text-border">|</span>
              {(["team", "model"] as const).map((b) => (
                <Link key={b} href={link({ by: b })} className={b === by ? "rounded bg-surface-2 px-2 py-1 font-medium" : "px-2 py-1 text-muted hover:text-text"}>
                  by {b}
                </Link>
              ))}
            </div>
          }
        />
        <SpendChart rows={daily} />
      </Card>

      <Card className="mt-6">
        <CardHeader title="Latency by model" description="Successful requests served upstream (cache hits excluded)." />
        {latency.length === 0 ? (
          <Empty>No requests in this period.</Empty>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>Model</Th>
                <Th className="text-right">Requests</Th>
                <Th className="text-right">Latency p50</Th>
                <Th className="text-right">Latency p95</Th>
                <Th className="text-right">TTFT p50</Th>
                <Th className="text-right">TTFT p95</Th>
              </tr>
            </thead>
            <tbody>
              {latency.map((row) => (
                <tr key={row.model}>
                  <Td className="font-medium">{row.model}</Td>
                  <Td className="text-right tabular-nums">{count(row.requests)}</Td>
                  <Td className="text-right tabular-nums">{ms(row.p50_ms)}</Td>
                  <Td className="text-right tabular-nums">{ms(row.p95_ms)}</Td>
                  <Td className="text-right tabular-nums">{ms(row.ttft_p50_ms)}</Td>
                  <Td className="text-right tabular-nums">{ms(row.ttft_p95_ms)}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>

      <Card className="mt-6">
        <CardHeader title="Recent requests" description="Newest first. A trace id opens the request's trace in Grafana." />
        <RequestFilters teams={teams.map((t) => ({ id: t.id, name: t.name }))} />
        {page.rows.length === 0 ? (
          <Empty>No requests match.</Empty>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>Time</Th>
                <Th>Team / key</Th>
                <Th>Model</Th>
                <Th>Status</Th>
                <Th>Cache</Th>
                <Th className="text-right">Tokens in / out</Th>
                <Th className="text-right">Cost</Th>
                <Th className="text-right">Latency</Th>
                <Th>Trace</Th>
              </tr>
            </thead>
            <tbody>
              {page.rows.map((row) => {
                const trace = row.trace_id ? traceUrl(ui.grafana_url, row.trace_id, row.created_at) : null;
                return (
                  <tr key={row.id}>
                    <Td className="whitespace-nowrap text-muted">{dateTime(row.created_at)}</Td>
                    <Td>
                      {row.team}
                      <span className="text-muted"> / {row.key || "—"}</span>
                    </Td>
                    <Td>
                      <div>{row.model ?? <span className="text-muted">none</span>}</div>
                      {row.requested_model !== row.model ? <div className="text-xs text-muted">asked {row.requested_model}</div> : null}
                    </Td>
                    <Td>
                      <Badge tone={row.http_status >= 500 ? "bad" : row.http_status >= 400 ? "warn" : "ok"}>
                        {row.http_status} {row.status}
                      </Badge>
                      {row.fallback_used ? <span className="ml-1"><Badge tone="warn">fallback</Badge></span> : null}
                    </Td>
                    <Td>{row.cache_status.endsWith("hit") ? <Badge tone="accent">{row.cache_status}</Badge> : <span className="text-muted">{row.cache_status}</span>}</Td>
                    <Td className="text-right tabular-nums">
                      {count(row.input_tokens)} / {count(row.output_tokens)}
                    </Td>
                    <Td className="text-right tabular-nums">
                      {usd(row.cost_usd)}
                      {Number(row.saved_usd) > 0 ? <div className="text-xs text-ok">saved {usd(row.saved_usd)}</div> : null}
                    </Td>
                    <Td className="text-right tabular-nums">{ms(row.latency_ms)}</Td>
                    <Td>
                      {trace ? (
                        <a href={trace} target="_blank" rel="noreferrer" className="font-mono text-xs text-accent hover:underline">
                          {row.trace_id?.slice(0, 8)}…
                        </a>
                      ) : (
                        <span className="font-mono text-xs text-muted">{row.trace_id ? `${row.trace_id.slice(0, 8)}…` : "—"}</span>
                      )}
                    </Td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
        )}
        {page.next_before ? (
          <div className="flex justify-end px-5 py-3">
            <Link href={link({ before: page.next_before })} className="text-sm text-accent hover:underline">
              Older requests →
            </Link>
          </div>
        ) : null}
      </Card>
    </>
  );
}
