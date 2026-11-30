import type { Metadata } from "next";
import Link from "next/link";

import { PageHeader } from "@/components/nav";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { Empty, Table, Td, Th } from "@/components/ui/table";
import { load, serverApi } from "@/lib/api/server";
import { relative } from "@/lib/format";

import { NewPrompt } from "./prompts-client";

export const metadata: Metadata = { title: "Prompts" };

export default async function PromptsPage() {
  const prompts = await load((await serverApi()).GET("/admin/api/prompts"));
  return (
    <>
      <PageHeader
        title="Prompts"
        description="Versioned templates. Clients ask for a label (production) or pin a version; moving a label rolls every follower forward or back within 5 s."
        action={<NewPrompt />}
      />
      <Card>
        {prompts.length === 0 ? (
          <Empty>No prompts yet.</Empty>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>Prompt</Th>
                <Th className="text-right">Latest</Th>
                <Th>Labels</Th>
                <Th>Updated</Th>
              </tr>
            </thead>
            <tbody>
              {prompts.map((p) => (
                <tr key={p.name}>
                  <Td>
                    <Link href={`/prompts/${encodeURIComponent(p.name)}`} className="font-medium text-accent hover:underline">
                      {p.name}
                    </Link>
                    {p.description ? <div className="text-xs text-muted">{p.description}</div> : null}
                  </Td>
                  <Td className="text-right tabular-nums">v{p.latest_version}</Td>
                  <Td className="space-x-1">
                    {Object.keys(p.labels).length ? (
                      Object.entries(p.labels).map(([label, version]) => (
                        <Badge key={label} tone={label === "production" ? "ok" : "neutral"}>
                          {label} → v{version}
                        </Badge>
                      ))
                    ) : (
                      <span className="text-muted">none</span>
                    )}
                  </Td>
                  <Td className="text-muted">{relative(p.updated_at)}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
    </>
  );
}
