"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { PromptEditor, type Message } from "@/components/prompt-editor";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/field";
import { api, unwrap } from "@/lib/api/browser";

const STARTER: Message[] = [
  { role: "system", content: "You are a helpful assistant for {{product}}." },
  { role: "user", content: "{{question}}" },
];

/** A new prompt is its first version: name, optional description, messages. */
export function NewPrompt() {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [messages, setMessages] = useState<Message[]>(STARTER);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const name = String(form.get("name"));
    setBusy(true);
    setError(null);
    try {
      await unwrap(
        api.POST("/admin/api/prompts/{name}/versions", {
          params: { path: { name } },
          body: {
            messages,
            description: String(form.get("description") || "") || null,
            note: "first version",
          },
        }),
      );
      router.push(`/prompts/${encodeURIComponent(name)}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save the prompt.");
      setBusy(false);
    }
  }

  if (!open) return <Button onClick={() => setOpen(true)}>New prompt</Button>;
  return (
    <Card className="w-full p-5">
      <form onSubmit={submit} className="space-y-4" aria-label="New prompt">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Name" hint="Lowercase letters, digits, '.', '_' and '-'. Clients ask for it by name.">
            <Input name="name" required pattern="[a-z0-9][a-z0-9._\-]{0,63}" />
          </Field>
          <Field label="Description">
            <Input name="description" placeholder="optional" />
          </Field>
        </div>
        <PromptEditor value={messages} onChange={setMessages} />
        {error ? <Alert>{error}</Alert> : null}
        <div className="flex gap-2">
          <Button type="submit" disabled={busy}>Save version 1</Button>
          <Button variant="secondary" onClick={() => setOpen(false)}>Cancel</Button>
        </div>
      </form>
    </Card>
  );
}

/** A new version, starting from the latest one. */
export function NewVersion({ name, latest }: { name: string; latest: Message[] }) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [messages, setMessages] = useState<Message[]>(latest);
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await unwrap(
        api.POST("/admin/api/prompts/{name}/versions", {
          params: { path: { name } },
          body: { messages, note: note || null },
        }),
      );
      setOpen(false);
      setNote("");
      router.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save the version.");
    } finally {
      setBusy(false);
    }
  }

  if (!open) {
    return (
      <Button
        onClick={() => {
          setMessages(latest);
          setOpen(true);
        }}
      >
        New version
      </Button>
    );
  }
  return (
    <Card className="w-full p-5">
      <form onSubmit={submit} className="space-y-4" aria-label="New version">
        <p className="text-sm text-muted">
          Versions are immutable. Saving creates the next version; labels stay where they are until you move them.
        </p>
        <PromptEditor value={messages} onChange={setMessages} />
        <Field label="What changed">
          <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="optional note" maxLength={500} />
        </Field>
        {error ? <Alert>{error}</Alert> : null}
        <div className="flex gap-2">
          <Button type="submit" disabled={busy}>Save version</Button>
          <Button variant="secondary" onClick={() => setOpen(false)}>Cancel</Button>
        </div>
      </form>
    </Card>
  );
}

/** Point a label at a version: roll forward, roll back, or add a new label. */
export function MoveLabel({ name, versions, label }: { name: string; versions: number[]; label?: { label: string; version: number } }) {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const target = label?.label ?? String(form.get("label")).trim();
    setBusy(true);
    setError(null);
    try {
      await unwrap(
        api.PUT("/admin/api/prompts/{name}/labels/{label}", {
          params: { path: { name, label: target } },
          body: { version: Number(form.get("version")) },
        }),
      );
      router.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not move the label.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="flex flex-wrap items-center gap-2" aria-label={label ? `Move ${label.label}` : "Add a label"}>
      {label ? null : <Input name="label" placeholder="new label" required pattern="[a-z0-9][a-z0-9._\-]{0,31}" className="h-8 w-36" aria-label="Label" />}
      <Select name="version" defaultValue={label?.version ?? versions[0]} className="h-8 w-28" aria-label="Version">
        {versions.map((v) => (
          <option key={v} value={v}>v{v}</option>
        ))}
      </Select>
      <Button type="submit" variant="secondary" size="sm" disabled={busy}>
        {label ? "Move" : "Add label"}
      </Button>
      {error ? <span className="text-xs text-bad">{error}</span> : null}
    </form>
  );
}
