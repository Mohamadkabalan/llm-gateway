"use client";

import { Field, Input } from "@/components/ui/field";
import { list, optionalNumber, optionalText } from "@/lib/format";

export type LimitValues = {
  monthly_budget_usd?: string | null;
  soft_budget_usd?: string | null;
  rpm_limit?: number | null;
  tpm_limit?: number | null;
  allowed_models?: string[] | null;
};

/** The limit inputs shared by teams and keys. Empty means "no limit". */
export function LimitFields({ initial }: { initial?: LimitValues }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
      <Field label="Monthly budget (USD)" hint="Hard limit: requests get 429.">
        <Input name="monthly_budget_usd" inputMode="decimal" placeholder="none" defaultValue={initial?.monthly_budget_usd ?? ""} />
      </Field>
      <Field label="Soft budget (USD)" hint="Alerts once a month.">
        <Input name="soft_budget_usd" inputMode="decimal" placeholder="none" defaultValue={initial?.soft_budget_usd ?? ""} />
      </Field>
      <Field label="Requests / minute">
        <Input name="rpm_limit" inputMode="numeric" placeholder="none" defaultValue={initial?.rpm_limit ?? ""} />
      </Field>
      <Field label="Tokens / minute">
        <Input name="tpm_limit" inputMode="numeric" placeholder="none" defaultValue={initial?.tpm_limit ?? ""} />
      </Field>
      <Field label="Allowed models" hint="Comma-separated; empty: all.">
        <Input name="allowed_models" placeholder="all" defaultValue={initial?.allowed_models?.join(", ") ?? ""} />
      </Field>
    </div>
  );
}

/** Form values → the admin API's limit fields (null clears a limit). */
export function readLimits(form: FormData): Required<LimitValues> {
  const models = list(form.get("allowed_models"));
  return {
    monthly_budget_usd: optionalText(form.get("monthly_budget_usd")),
    soft_budget_usd: optionalText(form.get("soft_budget_usd")),
    rpm_limit: optionalNumber(form.get("rpm_limit")),
    tpm_limit: optionalNumber(form.get("tpm_limit")),
    allowed_models: models.length ? models : null,
  };
}
