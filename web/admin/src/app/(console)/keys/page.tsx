import type { Metadata } from "next";

import { PageHeader } from "@/components/nav";
import { Card } from "@/components/ui/card";
import { Empty } from "@/components/ui/table";
import { load, serverApi } from "@/lib/api/server";

import { KeyFilters, KeysTable, NewKey } from "./keys-client";

export const metadata: Metadata = { title: "Keys" };

export default async function KeysPage({
  searchParams,
}: {
  searchParams: Promise<{ team_id?: string; status?: string }>;
}) {
  const { team_id, status } = await searchParams;
  const api = await serverApi();
  const [teams, keys] = await Promise.all([
    load(api.GET("/admin/api/teams")),
    load(
      api.GET("/admin/api/keys", {
        params: {
          query: {
            team_id: team_id || undefined,
            status: status === "active" || status === "revoked" ? status : undefined,
          },
        },
      }),
    ),
  ]);
  return (
    <>
      <PageHeader
        title="API keys"
        description="Virtual keys for the gateway. A key's secret is shown once, when it is created."
        action={<NewKey teams={teams.map((t) => ({ id: t.id, name: t.name }))} />}
      />
      <KeyFilters teams={teams.map((t) => ({ id: t.id, name: t.name }))} teamId={team_id ?? ""} status={status ?? ""} />
      <Card>{keys.length === 0 ? <Empty>No keys match.</Empty> : <KeysTable keys={keys} />}</Card>
    </>
  );
}
