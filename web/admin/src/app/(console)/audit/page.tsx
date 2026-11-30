import type { Metadata } from "next";
import Link from "next/link";

import { PageHeader } from "@/components/nav";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { Empty, Table, Td, Th } from "@/components/ui/table";
import { load, serverApi } from "@/lib/api/server";
import { dateTime } from "@/lib/format";

export const metadata: Metadata = { title: "Audit log" };

const PAGE = 100;

export default async function AuditPage({ searchParams }: { searchParams: Promise<{ before_id?: string }> }) {
  const { before_id } = await searchParams;
  const before = before_id && /^\d+$/.test(before_id) ? Number(before_id) : undefined;
  const entries = await load(
    (await serverApi()).GET("/admin/api/audit", { params: { query: { limit: PAGE, before_id: before } } }),
  );
  const last = entries.at(-1);
  return (
    <>
      <PageHeader title="Audit log" description="Every admin change and sign-in attempt. Append-only." />
      <Card>
        {entries.length === 0 ? (
          <Empty>Nothing recorded yet.</Empty>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>Time</Th>
                <Th>Actor</Th>
                <Th>Action</Th>
                <Th>Target</Th>
                <Th>Details</Th>
                <Th>Address</Th>
              </tr>
            </thead>
            <tbody>
              {entries.map((e) => (
                <tr key={e.id}>
                  <Td className="whitespace-nowrap text-muted">{dateTime(e.at)}</Td>
                  <Td>{e.actor}</Td>
                  <Td>
                    <Badge tone={e.action.endsWith("failure") || e.action.endsWith("throttled") ? "bad" : e.action.startsWith("login") ? "neutral" : "accent"}>
                      {e.action}
                    </Badge>
                  </Td>
                  <Td>{e.target ?? "—"}</Td>
                  <Td>
                    {Object.keys(e.details).length ? (
                      <code className="block max-w-md truncate text-xs text-muted" title={JSON.stringify(e.details)}>
                        {JSON.stringify(e.details)}
                      </code>
                    ) : (
                      "—"
                    )}
                  </Td>
                  <Td className="text-xs text-muted">{e.ip ?? "—"}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
        {entries.length === PAGE && last ? (
          <div className="flex justify-end px-5 py-3">
            <Link href={`/audit?before_id=${last.id}`} className="text-sm text-accent hover:underline">
              Older entries →
            </Link>
          </div>
        ) : null}
      </Card>
    </>
  );
}
