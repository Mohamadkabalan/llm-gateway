"use client";

import { useRouter } from "next/navigation";
import { Fragment, useState, type FormEvent } from "react";

import { LimitFields, readLimits } from "@/components/limits-form";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/field";
import { Table, Td, Th } from "@/components/ui/table";
import { Utilization } from "@/components/utilization";
import { api, unwrap } from "@/lib/api/browser";
import type { Team } from "@/lib/api/types";
import { count, usd } from "@/lib/format";

function useSubmit(action: (form: FormData) => Promise<unknown>, done: () => void) {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await action(new FormData(event.currentTarget));
      done();
      router.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  }
  return { onSubmit, error, busy };
}

export function NewTeam() {
  const [open, setOpen] = useState(false);
  const { onSubmit, error, busy } = useSubmit(
    (form) => unwrap(api.POST("/admin/api/teams", { body: { name: String(form.get("name")), ...readLimits(form) } })),
    () => setOpen(false),
  );
  if (!open) return <Button onClick={() => setOpen(true)}>New team</Button>;
  return (
    <Card className="w-full p-5">
      <form onSubmit={onSubmit} className="space-y-4" aria-label="New team">
        <Field label="Name" hint="Letters, digits, '.', '_' and '-'.">
          <Input name="name" required pattern="[A-Za-z0-9][A-Za-z0-9._\-]{0,63}" className="max-w-xs" />
        </Field>
        <LimitFields />
        {error ? <Alert>{error}</Alert> : null}
        <div className="flex gap-2">
          <Button type="submit" disabled={busy}>Create team</Button>
          <Button variant="secondary" onClick={() => setOpen(false)}>Cancel</Button>
        </div>
      </form>
    </Card>
  );
}

export function TeamsTable({ teams }: { teams: Team[] }) {
  const [editing, setEditing] = useState<string | null>(null);
  return (
    <Table>
      <thead>
        <tr>
          <Th>Team</Th>
          <Th className="text-right">Keys</Th>
          <Th className="text-right">Spend this month</Th>
          <Th className="text-right">Budget</Th>
          <Th className="w-56">Used</Th>
          <Th>RPM / TPM</Th>
          <Th />
        </tr>
      </thead>
      <tbody>
        {teams.map((team) => (
          <Fragment key={team.id}>
            <tr>
              <Td className="font-medium">{team.name}</Td>
              <Td className="text-right tabular-nums">{count(team.keys)}</Td>
              <Td className="text-right tabular-nums">{usd(team.spent_usd)}</Td>
              <Td className="text-right tabular-nums">
                {team.monthly_budget_usd ? usd(team.monthly_budget_usd) : <span className="text-muted">none</span>}
                {team.soft_budget_usd ? <div className="text-xs text-muted">alert at {usd(team.soft_budget_usd)}</div> : null}
              </Td>
              <Td>{team.utilization == null ? <span className="text-muted">—</span> : <Utilization value={team.utilization} />}</Td>
              <Td className="tabular-nums text-muted">
                {team.rpm_limit ?? "∞"} / {team.tpm_limit ?? "∞"}
              </Td>
              <Td className="text-right">
                <Button variant="ghost" size="sm" onClick={() => setEditing(editing === team.id ? null : team.id)}>
                  {editing === team.id ? "Close" : "Edit limits"}
                </Button>
              </Td>
            </tr>
            {editing === team.id ? (
              <tr>
                <Td colSpan={7} className="bg-surface-2/50">
                  <EditTeam team={team} done={() => setEditing(null)} />
                </Td>
              </tr>
            ) : null}
          </Fragment>
        ))}
      </tbody>
    </Table>
  );
}

function EditTeam({ team, done }: { team: Team; done: () => void }) {
  const { onSubmit, error, busy } = useSubmit(
    (form) =>
      unwrap(api.PATCH("/admin/api/teams/{team_id}", { params: { path: { team_id: team.id } }, body: readLimits(form) })),
    done,
  );
  return (
    <form onSubmit={onSubmit} className="space-y-3 py-2" aria-label={`Limits for ${team.name}`}>
      <LimitFields initial={team} />
      {error ? <Alert>{error}</Alert> : null}
      <Button type="submit" size="sm" disabled={busy}>Save limits</Button>
    </form>
  );
}
