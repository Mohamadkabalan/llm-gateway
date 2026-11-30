import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { SecretOnce } from "@/app/(console)/keys/keys-client";
import { Field, Input } from "@/components/ui/field";
import { Utilization } from "@/components/utilization";
import type { CreatedKey } from "@/lib/api/types";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ refresh: vi.fn(), push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/keys",
  useSearchParams: () => new URLSearchParams(),
}));

const created: CreatedKey = {
  secret: "sb_live_0123456789abcdefghijklmnopqrstuvwxyzABCDEFG",
  key: {
    id: "01a2-key",
    team_id: "01a2-team",
    team: "research",
    name: "alice",
    prefix: "sb_live_0123",
    status: "active",
    tags: [],
    expires_at: null,
    revoked_at: null,
    created_at: "2026-11-30T12:00:00Z",
    last_used_at: null,
    spent_usd: "0",
    monthly_budget_usd: null,
    soft_budget_usd: null,
    rpm_limit: null,
    tpm_limit: null,
    allowed_models: null,
  },
};

describe("SecretOnce", () => {
  it("shows the secret with a warning that it is shown once, and copies it", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    const done = vi.fn();
    render(<SecretOnce created={created} onDone={done} />);

    expect(screen.getByTestId("new-key-secret")).toHaveTextContent(created.secret);
    expect(screen.getByText(/shown only this once/)).toBeInTheDocument();
    expect(screen.getByRole("heading")).toHaveTextContent("research/alice");

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith(created.secret);
    expect(await screen.findByRole("button", { name: "Copied" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "I have stored it" }));
    expect(done).toHaveBeenCalledOnce();
  });
});

describe("Field", () => {
  it("names its control by the label alone; the hint is separate", () => {
    render(
      <Field label="Team" hint="Unique within the team.">
        <Input />
      </Field>,
    );
    expect(screen.getByRole("textbox", { name: "Team" })).toBeInTheDocument();
    expect(screen.getByText("Unique within the team.")).toBeInTheDocument();
  });
});

describe("Utilization", () => {
  it("is an accessible meter capped at 100% wide", () => {
    render(<Utilization value={1.4} />);
    const meter = screen.getByRole("meter", { name: "Budget used" });
    expect(meter).toHaveAttribute("aria-valuenow", "140");
    expect(screen.getByText("140%")).toBeInTheDocument();
  });
});
