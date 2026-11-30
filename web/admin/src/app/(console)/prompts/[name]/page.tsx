import type { Metadata } from "next";
import Link from "next/link";

import { PageHeader } from "@/components/nav";
import { Badge } from "@/components/ui/badge";
import { Card, CardHeader } from "@/components/ui/card";
import { Empty, Table, Td, Th } from "@/components/ui/table";
import { load, serverApi } from "@/lib/api/server";
import { lineDiff, templateText } from "@/lib/diff";
import { count, dateTime, ms, percent, relative, usd } from "@/lib/format";
import { cn } from "@/lib/utils";

import { MoveLabel, NewVersion } from "../prompts-client";

type Props = {
  params: Promise<{ name: string }>;
  searchParams: Promise<{ a?: string; b?: string }>;
};

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  return { title: decodeURIComponent((await params).name) };
}

export default async function PromptPage({ params, searchParams }: Props) {
  const name = decodeURIComponent((await params).name);
  const search = await searchParams;
  const prompt = await load((await serverApi()).GET("/admin/api/prompts/{name}", { params: { path: { name } } }));
  const numbers = prompt.versions.map((v) => v.version);
  const latest = prompt.versions[0];
  const labelsByVersion = new Map<number, string[]>();
  for (const l of prompt.labels) labelsByVersion.set(l.version, [...(labelsByVersion.get(l.version) ?? []), l.label]);

  // Compare ?a=&b=, defaulting to the latest version against the one before it.
  const pick = (raw: string | undefined, fallback: number | undefined) =>
    numbers.includes(Number(raw)) ? Number(raw) : fallback;
  const b = pick(search.b, numbers[0]);
  const a = pick(search.a, numbers[1] ?? numbers[0]);
  const before = prompt.versions.find((v) => v.version === a);
  const after = prompt.versions.find((v) => v.version === b);
  const diff = before && after ? lineDiff(templateText(before.messages), templateText(after.messages)) : [];
  const changed = diff.some((line) => line.kind !== "same");

  return (
    <>
      <PageHeader
        title={prompt.name}
        description={prompt.description ?? `Created by ${prompt.created_by}, ${relative(prompt.created_at)}.`}
        action={latest ? <NewVersion name={prompt.name} latest={latest.messages} /> : null}
      />

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader title="Labels" description="Movable pointers. Requests without a version or label use production." />
          <Table>
            <tbody>
              {prompt.labels.map((l) => (
                <tr key={l.label}>
                  <Td className="w-32">
                    <Badge tone={l.label === "production" ? "ok" : "neutral"}>{l.label}</Badge>
                  </Td>
                  <Td>
                    <span className="font-medium">v{l.version}</span>
                    <div className="text-xs text-muted">
                      by {l.updated_by}, {relative(l.updated_at)}
                    </div>
                  </Td>
                  <Td className="text-right">
                    <MoveLabel name={prompt.name} versions={numbers} label={{ label: l.label, version: l.version }} />
                  </Td>
                </tr>
              ))}
              <tr>
                <Td colSpan={3}>
                  <MoveLabel name={prompt.name} versions={numbers} />
                </Td>
              </tr>
            </tbody>
          </Table>
        </Card>

        <Card>
          <CardHeader title="By version" description="Last 30 days, from the usage ledger." />
          {prompt.usage.length === 0 ? (
            <Empty>No requests have used this prompt yet.</Empty>
          ) : (
            <Table>
              <thead>
                <tr>
                  <Th>Version</Th>
                  <Th className="text-right">Requests</Th>
                  <Th className="text-right">Spend</Th>
                  <Th className="text-right">Latency p50</Th>
                  <Th className="text-right">5xx</Th>
                </tr>
              </thead>
              <tbody>
                {prompt.usage.map((u) => (
                  <tr key={u.version}>
                    <Td>v{u.version}</Td>
                    <Td className="text-right tabular-nums">{count(u.requests)}</Td>
                    <Td className="text-right tabular-nums">{usd(u.spent_usd)}</Td>
                    <Td className="text-right tabular-nums">{ms(u.latency_p50_ms)}</Td>
                    <Td className="text-right tabular-nums">{percent(u.error_rate)}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          )}
        </Card>
      </div>

      {numbers.length > 1 ? (
        <Card className="mt-6">
          <CardHeader
            title={`Changes from v${a} to v${b}`}
            action={
              <form className="flex items-center gap-2 text-sm" action={`/prompts/${encodeURIComponent(prompt.name)}`}>
                <label className="sr-only" htmlFor="diff-a">From</label>
                <select id="diff-a" name="a" defaultValue={a} className="h-8 rounded-md border border-border bg-surface px-2">
                  {numbers.map((v) => <option key={v} value={v}>v{v}</option>)}
                </select>
                <span className="text-muted">→</span>
                <label className="sr-only" htmlFor="diff-b">To</label>
                <select id="diff-b" name="b" defaultValue={b} className="h-8 rounded-md border border-border bg-surface px-2">
                  {numbers.map((v) => <option key={v} value={v}>v{v}</option>)}
                </select>
                <button type="submit" className="h-8 rounded-md border border-border px-3 hover:bg-surface-2">Compare</button>
              </form>
            }
          />
          {changed ? (
            <pre className="overflow-x-auto py-3 font-mono text-xs leading-relaxed" data-testid="prompt-diff">
              {diff.map((line, i) => (
                <div
                  key={i}
                  className={cn(
                    "px-5",
                    line.kind === "add" && "bg-ok/10 text-ok",
                    line.kind === "del" && "bg-bad/10 text-bad line-through decoration-bad/40",
                  )}
                >
                  <span className="mr-3 inline-block w-3 select-none text-muted">
                    {line.kind === "add" ? "+" : line.kind === "del" ? "−" : " "}
                  </span>
                  {line.text || " "}
                </div>
              ))}
            </pre>
          ) : (
            <Empty>No differences.</Empty>
          )}
        </Card>
      ) : null}

      <h2 className="mb-3 mt-8 text-sm font-semibold">Versions</h2>
      <div className="space-y-4">
        {prompt.versions.map((v) => (
          <Card key={v.version} id={`v${v.version}`}>
            <CardHeader
              title={`Version ${v.version}`}
              description={`${v.note ? `${v.note} · ` : ""}by ${v.created_by}, ${dateTime(v.created_at)}`}
              action={
                <div className="flex gap-1">
                  {(labelsByVersion.get(v.version) ?? []).map((label) => (
                    <Badge key={label} tone={label === "production" ? "ok" : "neutral"}>{label}</Badge>
                  ))}
                  {v.version !== b ? (
                    <Link
                      href={`/prompts/${encodeURIComponent(prompt.name)}?a=${v.version}&b=${b}`}
                      className="ml-2 text-xs text-accent hover:underline"
                    >
                      compare with v{b}
                    </Link>
                  ) : null}
                </div>
              }
            />
            <div className="space-y-2 px-5 py-4">
              {v.messages.map((m, i) => (
                <div key={i}>
                  <div className="text-xs font-medium uppercase tracking-wide text-muted">{m.role}</div>
                  <pre className="mt-1 whitespace-pre-wrap break-words font-mono text-sm">{m.content}</pre>
                </div>
              ))}
              <p className="pt-1 text-xs text-muted">
                Variables: {v.variables.length ? v.variables.join(", ") : "none"}
              </p>
            </div>
          </Card>
        ))}
      </div>
    </>
  );
}
