import { describe, expect, it } from "vitest";

import { axisUsd, pivot } from "@/components/spend-chart";
import { readLimits } from "@/components/limits-form";
import type { DailySpend } from "@/lib/api/types";
import { count, list, ms, optionalNumber, percent, relative, traceUrl, usd } from "@/lib/format";

describe("usd", () => {
  it("formats decimal strings without float surprises", () => {
    expect(usd("12.5")).toBe("$12.50");
    expect(usd("0")).toBe("$0.00");
    expect(usd(null)).toBe("—");
    expect(usd("not money")).toBe("—");
  });
  it("keeps precision for sub-cent amounts", () => {
    expect(usd("0.000266")).toBe("$0.000266");
    expect(usd("0.0029")).toBe("$0.0029");
  });
});

describe("small formatters", () => {
  it("formats percent, ms, counts", () => {
    expect(percent(0.291)).toBe("29.1%");
    expect(percent(null)).toBe("—");
    expect(ms(632.4)).toBe("632 ms");
    expect(ms(1530)).toBe("1.53 s");
    expect(count(12345)).toBe("12,345");
  });
  it("describes relative times", () => {
    const now = Date.parse("2026-11-30T12:00:00Z");
    expect(relative("2026-11-30T11:59:30Z", now)).toBe("30s ago");
    expect(relative("2026-11-30T09:00:00Z", now)).toBe("3h ago");
    expect(relative(null, now)).toBe("never");
  });
});

describe("traceUrl", () => {
  it("links to Grafana Explore with the trace id", () => {
    const url = traceUrl("http://grafana:3000", "abc123", "2026-11-30T12:00:00Z");
    expect(url).toMatch(/^http:\/\/grafana:3000\/explore\?/);
    expect(decodeURIComponent(url!)).toContain('"query":"abc123"');
  });
  it("is null without a Grafana URL", () => {
    expect(traceUrl(null, "abc", "2026-11-30T12:00:00Z")).toBeNull();
  });
});

describe("form parsing", () => {
  it("reads optional numbers and lists", () => {
    expect(optionalNumber("")).toBeNull();
    expect(optionalNumber(" 60 ")).toBe(60);
    expect(() => optionalNumber("sixty")).toThrow();
    expect(list("a, b,, c ")).toEqual(["a", "b", "c"]);
  });
  it("turns empty limit fields into nulls (no limit)", () => {
    const form = new FormData();
    form.set("monthly_budget_usd", "25");
    form.set("soft_budget_usd", "");
    form.set("rpm_limit", "100");
    form.set("tpm_limit", "");
    form.set("allowed_models", "");
    expect(readLimits(form)).toEqual({
      monthly_budget_usd: "25",
      soft_budget_usd: null,
      rpm_limit: 100,
      tpm_limit: null,
      allowed_models: null,
    });
  });
});

describe("spend chart", () => {
  const row = (day: string, group: string, spent: string): DailySpend => ({
    day,
    group,
    spent_usd: spent,
    requests: 1,
  });

  it("pivots rows into one stacked bar per day", () => {
    const { data, groups } = pivot([row("2026-11-02", "a", "1"), row("2026-11-01", "a", "2"), row("2026-11-01", "b", "3")]);
    expect(groups).toEqual(["a", "b"]);
    expect(data).toEqual([
      { day: "2026-11-01", a: 2, b: 3 },
      { day: "2026-11-02", a: 1 },
    ]);
  });

  it("folds groups past the top five into 'other'", () => {
    const rows = ["a", "b", "c", "d", "e", "f", "g"].map((g, i) => row("2026-11-01", g, String(10 - i)));
    const { data, groups } = pivot(rows);
    expect(groups).toEqual(["a", "b", "c", "d", "e", "other"]);
    expect(data[0]?.other).toBe(4 + 5);
  });

  it("labels the axis evenly", () => {
    expect(axisUsd(0)).toBe("$0");
    expect(axisUsd(0.005)).toBe("$0.005");
    expect(axisUsd(0.0155)).toBe("$0.0155");
    expect(axisUsd(1200)).toBe("$1,200");
  });
});
