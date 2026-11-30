import type { Metadata } from "next";

import { PageHeader } from "@/components/nav";
import { Card } from "@/components/ui/card";
import { Empty } from "@/components/ui/table";
import { load, serverApi } from "@/lib/api/server";

import { NewTeam, TeamsTable } from "./teams-client";

export const metadata: Metadata = { title: "Teams" };

export default async function TeamsPage() {
  const teams = await load((await serverApi()).GET("/admin/api/teams"));
  return (
    <>
      <PageHeader
        title="Teams and budgets"
        description="Monthly budgets are by UTC calendar month. Changes reach every gateway within a second."
        action={<NewTeam />}
      />
      <Card>{teams.length === 0 ? <Empty>No teams yet. Create one to issue keys.</Empty> : <TeamsTable teams={teams} />}</Card>
    </>
  );
}
