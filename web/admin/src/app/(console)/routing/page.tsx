import type { Metadata } from "next";

import { PageHeader } from "@/components/nav";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Card, CardHeader } from "@/components/ui/card";
import { Empty, Table, Td, Th } from "@/components/ui/table";
import { load, serverApi } from "@/lib/api/server";
import { dateTime, relative } from "@/lib/format";

import { Breakers, ReloadButton } from "./routing-client";

export const metadata: Metadata = { title: "Routing" };

export default async function RoutingPage() {
  const view = await load((await serverApi()).GET("/admin/api/routing"));
  const versions = new Set(view.replicas.map((r) => r.version));
  return (
    <>
      <PageHeader
        title="Routing"
        description="Read-only: the config lives in git. Edits to the file reload within a second; Reload asks every replica now."
        action={<ReloadButton />}
      />
      {view.problems.length ? (
        <div className="mb-6">
          <Alert>
            <div className="font-medium">{view.source} is invalid; gateways keep their previous config.</div>
            <ul className="mt-1 list-disc pl-5">{view.problems.map((p) => <li key={p}>{p}</li>)}</ul>
          </Alert>
        </div>
      ) : null}

      <Card>
        <CardHeader
          title="Gateway replicas"
          description={`File version ${view.version ?? "invalid"}. Replicas report every 15 s.`}
        />
        {view.replicas.length === 0 ? (
          <Empty>No replica has reported in the last minute.</Empty>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>Replica</Th>
                <Th>Config</Th>
                <Th>Pricing</Th>
                <Th>Providers</Th>
                <Th>Last reload</Th>
                <Th>Reported</Th>
              </tr>
            </thead>
            <tbody>
              {view.replicas.map((r) => (
                <tr key={r.replica}>
                  <Td className="font-mono text-xs">{r.replica}</Td>
                  <Td>
                    <code className="text-xs">{r.version}</code>{" "}
                    {r.version === view.version ? <Badge tone="ok">current</Badge> : <Badge tone="warn">differs from file</Badge>}
                  </Td>
                  <Td className="text-xs text-muted">{r.pricing_version ?? "none"}</Td>
                  <Td className="text-xs">
                    {r.providers.join(", ")}
                    {r.disabled_providers.length ? <div className="text-muted">disabled: {r.disabled_providers.join(", ")}</div> : null}
                  </Td>
                  <Td className="text-xs">
                    {r.last_reload ? (
                      <>
                        <Badge tone={r.last_reload.result === "error" ? "bad" : "ok"}>{r.last_reload.result}</Badge>{" "}
                        <span className="text-muted">{r.last_reload.trigger}, {dateTime(r.last_reload.at)}</span>
                        {r.last_reload.problems.length ? (
                          <ul className="mt-1 list-disc pl-4 text-bad">{r.last_reload.problems.map((p) => <li key={p}>{p}</li>)}</ul>
                        ) : null}
                      </>
                    ) : (
                      <span className="text-muted">none since start</span>
                    )}
                  </Td>
                  <Td className="text-xs text-muted">{relative(r.reported_at)}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
        {versions.size > 1 ? <div className="px-5 py-3"><Alert tone="warn">Replicas run different config versions.</Alert></div> : null}
      </Card>

      <Card className="mt-6">
        <CardHeader title="Circuit breakers" description="Shared in Redis by every replica; refreshed every 5 s." />
        <Breakers />
      </Card>

      <Card className="mt-6">
        <CardHeader title="Aliases" description="What clients ask for, and where it goes." />
        <Table>
          <thead>
            <tr>
              <Th>Alias</Th>
              <Th>Targets</Th>
              <Th>Fallbacks</Th>
              <Th>Cache</Th>
              <Th>Options</Th>
            </tr>
          </thead>
          <tbody>
            {view.aliases.map((a) => (
              <tr key={a.name}>
                <Td>
                  <div className="font-medium">{a.name}</div>
                  {a.description ? <div className="text-xs text-muted">{a.description}</div> : null}
                </Td>
                <Td className="text-xs">
                  {a.targets.map((t, i) => (
                    <div key={t}>
                      {t}
                      {a.targets.length > 1 ? <span className="text-muted"> ×{a.weights[i]}</span> : null}
                    </div>
                  ))}
                </Td>
                <Td className="text-xs">{a.fallbacks.length ? a.fallbacks.join(" → ") : <span className="text-muted">none</span>}</Td>
                <Td className="text-xs">{a.cache ?? <span className="text-muted">off</span>}</Td>
                <Td className="space-x-1 text-xs">
                  {a.sticky !== "none" ? <Badge>sticky: {a.sticky}</Badge> : null}
                  {a.hedge_after_s ? <Badge>hedge after {a.hedge_after_s}s</Badge> : null}
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      </Card>

      <Card className="mt-6">
        <CardHeader title="Rules" description="Evaluated top to bottom; the first match wins." />
        {view.rules.length === 0 ? (
          <Empty>No rules.</Empty>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>Rule</Th>
                <Th>When</Th>
                <Th>Use</Th>
              </tr>
            </thead>
            <tbody>
              {view.rules.map((rule) => (
                <tr key={rule.name}>
                  <Td className="font-medium">{rule.name}</Td>
                  <Td><code className="text-xs">{JSON.stringify(rule.when)}</code></Td>
                  <Td><code className="text-xs">{JSON.stringify(rule.use)}</code></Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>

      <Card className="mt-6">
        <CardHeader title={view.source} description="The active routing file." />
        <pre className="max-h-[32rem] overflow-auto px-5 py-4 font-mono text-xs leading-relaxed">{view.yaml}</pre>
      </Card>
    </>
  );
}
