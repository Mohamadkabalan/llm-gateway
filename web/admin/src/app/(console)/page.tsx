import type { Metadata } from "next";

import { PageHeader } from "@/components/nav";
import { Utilization } from "@/components/utilization";
import { Card, CardHeader, Stat } from "@/components/ui/card";
import { Empty, Table, Td, Th } from "@/components/ui/table";
import { load, serverApi } from "@/lib/api/server";
import { count, percent, usd } from "@/lib/format";

export const metadata: Metadata = { title: "Overview" };

export default async function OverviewPage() {
  const overview = await load((await serverApi()).GET("/admin/api/overview"));
  const month = new Date(overview.month_start).toLocaleDateString("en-GB", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
  return (
    <>
      <PageHeader title="Overview" description={`${month} (UTC), from the usage ledger.`} />
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-5">
        <Stat label="Spend" value={usd(overview.spent_usd)} />
        <Stat label="Saved by the cache" value={usd(overview.saved_usd)} />
        <Stat label="Requests" value={count(overview.requests)} />
        <Stat
          label="Error rate"
          value={percent(overview.error_rate)}
          tone={overview.error_rate > 0.05 ? "bad" : overview.error_rate > 0.01 ? "warn" : undefined}
          hint="5xx responses"
        />
        <Stat label="Cache hit rate" value={percent(overview.cache_hit_rate)} hint="on cached routes" />
      </div>
      <Card className="mt-6">
        <CardHeader title="Spend by team" description="This month, against each team's hard budget." />
        {overview.teams.length === 0 ? (
          <Empty>No teams yet.</Empty>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>Team</Th>
                <Th className="text-right">Requests</Th>
                <Th className="text-right">Spend</Th>
                <Th className="text-right">Budget</Th>
                <Th className="w-1/3">Used</Th>
              </tr>
            </thead>
            <tbody>
              {overview.teams.map((team) => {
                const budget = team.monthly_budget_usd ? Number(team.monthly_budget_usd) : null;
                const used = budget ? Number(team.spent_usd) / budget : null;
                return (
                  <tr key={team.team_id}>
                    <Td className="font-medium">{team.team}</Td>
                    <Td className="text-right tabular-nums">{count(team.requests)}</Td>
                    <Td className="text-right tabular-nums">{usd(team.spent_usd)}</Td>
                    <Td className="text-right tabular-nums">{budget === null ? "none" : usd(budget)}</Td>
                    <Td>{used === null ? <span className="text-muted">—</span> : <Utilization value={used} />}</Td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
        )}
      </Card>
    </>
  );
}
