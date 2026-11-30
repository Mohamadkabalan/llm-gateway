"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import type { FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/field";

const STATUSES = ["ok", "upstream_error", "invalid_request", "rate_limited", "budget_blocked", "client_cancelled", "unavailable"];
const CACHE = ["miss", "exact_hit", "semantic_hit", "bypass", "disabled"];

export function RequestFilters({ teams }: { teams: { id: string; name: string }[] }) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();

  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const next = new URLSearchParams(params.toString());
    next.delete("before");
    for (const [name, value] of new FormData(event.currentTarget)) {
      if (String(value)) next.set(name, String(value));
      else next.delete(name);
    }
    router.push(`${pathname}?${next.toString()}`);
  }

  return (
    <form onSubmit={apply} className="flex flex-wrap items-end gap-2 border-b border-border px-5 py-3" aria-label="Filter requests">
      <Select name="team_id" aria-label="Team" defaultValue={params.get("team_id") ?? ""} className="w-40">
        <option value="">All teams</option>
        {teams.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
      </Select>
      <Select name="status" aria-label="Status" defaultValue={params.get("status") ?? ""} className="w-44">
        <option value="">Any status</option>
        {STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}
      </Select>
      <Input name="model" aria-label="Model" placeholder="model or alias" defaultValue={params.get("model") ?? ""} className="w-48" />
      <Select name="cache" aria-label="Cache" defaultValue={params.get("cache") ?? ""} className="w-36">
        <option value="">Any cache</option>
        {CACHE.map((c) => <option key={c} value={c}>{c}</option>)}
      </Select>
      <Select name="fallback" aria-label="Fallback" defaultValue={params.get("fallback") ?? ""} className="w-36">
        <option value="">Fallback: any</option>
        <option value="true">Fell back</option>
        <option value="false">No fallback</option>
      </Select>
      <Button type="submit" variant="secondary" size="sm">Apply</Button>
    </form>
  );
}
