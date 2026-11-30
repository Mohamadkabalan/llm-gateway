"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Fragment, useState, type FormEvent } from "react";

import { LimitFields, readLimits } from "@/components/limits-form";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/field";
import { Table, Td, Th } from "@/components/ui/table";
import { api, unwrap } from "@/lib/api/browser";
import type { CreatedKey, Key } from "@/lib/api/types";
import { list, optionalNumber, relative, usd } from "@/lib/format";

type TeamRef = { id: string; name: string };

export function KeyFilters({ teams, teamId, status }: { teams: TeamRef[]; teamId: string; status: string }) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  function set(name: string, value: string) {
    const next = new URLSearchParams(params.toString());
    if (value) next.set(name, value);
    else next.delete(name);
    router.push(`${pathname}?${next.toString()}`);
  }
  return (
    <div className="mb-4 flex flex-wrap gap-3">
      <Select aria-label="Team" value={teamId} onChange={(e) => set("team_id", e.target.value)} className="w-48">
        <option value="">All teams</option>
        {teams.map((t) => (
          <option key={t.id} value={t.id}>{t.name}</option>
        ))}
      </Select>
      <Select aria-label="Status" value={status} onChange={(e) => set("status", e.target.value)} className="w-40">
        <option value="">Any status</option>
        <option value="active">Active</option>
        <option value="revoked">Revoked</option>
      </Select>
    </div>
  );
}

export function NewKey({ teams }: { teams: TeamRef[] }) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [created, setCreated] = useState<CreatedKey | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      const result = await unwrap(
        api.POST("/admin/api/keys", {
          body: {
            team_id: String(form.get("team_id")),
            name: String(form.get("name")),
            tags: list(form.get("tags")),
            expires_in_days: optionalNumber(form.get("expires_in_days")),
            ...readLimits(form),
          },
        }),
      );
      setCreated(result);
      setOpen(false);
      router.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create the key.");
    } finally {
      setBusy(false);
    }
  }

  if (created) return <SecretOnce created={created} onDone={() => setCreated(null)} />;
  if (!open) {
    return (
      <Button onClick={() => setOpen(true)} disabled={teams.length === 0}>
        New key
      </Button>
    );
  }
  return (
    <Card className="w-full p-5">
      <form onSubmit={submit} className="space-y-4" aria-label="New key">
        <div className="grid gap-3 sm:grid-cols-4">
          <Field label="Team">
            <Select name="team_id" required defaultValue="">
              <option value="" disabled>Choose…</option>
              {teams.map((t) => (
                <option key={t.id} value={t.id}>{t.name}</option>
              ))}
            </Select>
          </Field>
          <Field label="Name" hint="Unique within the team.">
            <Input name="name" required pattern="[A-Za-z0-9][A-Za-z0-9._\-]{0,63}" />
          </Field>
          <Field label="Tags" hint="Comma-separated, for routing rules.">
            <Input name="tags" placeholder="none" />
          </Field>
          <Field label="Expires in (days)">
            <Input name="expires_in_days" inputMode="numeric" placeholder="never" />
          </Field>
        </div>
        <LimitFields />
        {error ? <Alert>{error}</Alert> : null}
        <div className="flex gap-2">
          <Button type="submit" disabled={busy}>Create key</Button>
          <Button variant="secondary" onClick={() => setOpen(false)}>Cancel</Button>
        </div>
      </form>
    </Card>
  );
}

/** The new key's secret, shown exactly once. It is not kept anywhere in the UI. */
export function SecretOnce({ created, onDone }: { created: CreatedKey; onDone: () => void }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    await navigator.clipboard.writeText(created.secret);
    setCopied(true);
  }
  return (
    <Card className="w-full border-accent p-5" role="region" aria-label="New key secret">
      <h2 className="text-sm font-semibold">
        Key {created.key.team}/{created.key.name} created
      </h2>
      <p className="mt-1 text-sm text-muted">
        Copy the secret now. It is shown only this once: the gateway stores only its hash.
      </p>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <code data-testid="new-key-secret" className="flex-1 break-all rounded-md border border-border bg-surface-2 px-3 py-2 font-mono text-sm">
          {created.secret}
        </code>
        <Button variant="secondary" onClick={copy}>{copied ? "Copied" : "Copy"}</Button>
      </div>
      <Button className="mt-4" onClick={onDone}>I have stored it</Button>
    </Card>
  );
}

export function KeysTable({ keys }: { keys: Key[] }) {
  const [editing, setEditing] = useState<string | null>(null);
  return (
    <Table>
      <thead>
        <tr>
          <Th>Key</Th>
          <Th>Team</Th>
          <Th>Status</Th>
          <Th>Tags</Th>
          <Th className="text-right">Spend this month</Th>
          <Th>Limits</Th>
          <Th>Last used</Th>
          <Th />
        </tr>
      </thead>
      <tbody>
        {keys.map((key) => (
          <Fragment key={key.id}>
            <tr data-testid={`key-row-${key.name}`}>
              <Td>
                <div className="font-medium">{key.name}</div>
                <code className="text-xs text-muted">{key.prefix}…</code>
              </Td>
              <Td>{key.team}</Td>
              <Td>
                {key.status === "active" ? <Badge tone="ok">active</Badge> : <Badge tone="bad">revoked</Badge>}
                {key.expires_at ? <div className="mt-1 text-xs text-muted">expires {relative(key.expires_at).replace(" ago", "")}</div> : null}
              </Td>
              <Td className="space-x-1">{key.tags.length ? key.tags.map((t) => <Badge key={t}>{t}</Badge>) : <span className="text-muted">—</span>}</Td>
              <Td className="text-right tabular-nums">{usd(key.spent_usd)}</Td>
              <Td className="text-xs text-muted">
                {key.monthly_budget_usd ? `${usd(key.monthly_budget_usd)}/mo` : "no budget"}
                {key.rpm_limit ? ` · ${key.rpm_limit} rpm` : ""}
                {key.tpm_limit ? ` · ${key.tpm_limit} tpm` : ""}
                {key.allowed_models?.length ? ` · ${key.allowed_models.join(", ")}` : ""}
              </Td>
              <Td className="text-muted">{relative(key.last_used_at)}</Td>
              <Td className="whitespace-nowrap text-right">
                {key.status === "active" ? (
                  <>
                    <Button variant="ghost" size="sm" onClick={() => setEditing(editing === key.id ? null : key.id)}>
                      {editing === key.id ? "Close" : "Edit"}
                    </Button>
                    <Revoke keyId={key.id} name={key.name} />
                  </>
                ) : null}
              </Td>
            </tr>
            {editing === key.id ? (
              <tr>
                <Td colSpan={8} className="bg-surface-2/50">
                  <EditKey item={key} done={() => setEditing(null)} />
                </Td>
              </tr>
            ) : null}
          </Fragment>
        ))}
      </tbody>
    </Table>
  );
}

function Revoke({ keyId, name }: { keyId: string; name: string }) {
  const router = useRouter();
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  async function revoke() {
    setBusy(true);
    await unwrap(api.POST("/admin/api/keys/{key_id}/revoke", { params: { path: { key_id: keyId } } }));
    router.refresh();
  }
  if (!confirming) {
    return (
      <Button variant="danger" size="sm" onClick={() => setConfirming(true)} aria-label={`Revoke ${name}`}>
        Revoke
      </Button>
    );
  }
  return (
    <span className="inline-flex gap-1">
      <Button variant="danger" size="sm" onClick={revoke} disabled={busy} aria-label={`Confirm revoking ${name}`}>
        Confirm revoke
      </Button>
      <Button variant="ghost" size="sm" onClick={() => setConfirming(false)}>Keep</Button>
    </span>
  );
}

function EditKey({ item, done }: { item: Key; done: () => void }) {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      await unwrap(
        api.PATCH("/admin/api/keys/{key_id}", {
          params: { path: { key_id: item.id } },
          body: { ...readLimits(form), tags: list(form.get("tags")) },
        }),
      );
      done();
      router.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save.");
    }
  }
  return (
    <form onSubmit={submit} className="space-y-3 py-2" aria-label={`Limits for ${item.name}`}>
      <Field label="Tags">
        <Input name="tags" defaultValue={item.tags.join(", ")} className="max-w-md" />
      </Field>
      <LimitFields initial={item} />
      {error ? <Alert>{error}</Alert> : null}
      <Button type="submit" size="sm">Save</Button>
    </form>
  );
}
