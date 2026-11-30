"use client";

import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import type { DailySpend } from "@/lib/api/types";
import { usd } from "@/lib/format";

const COLORS = [1, 2, 3, 4, 5, 6].map((n) => `var(--chart-${n})`);
const MAX_SERIES = 6;

/** Rows of (day, group, spend) → one stacked bar per day; groups beyond the top five
 * by total spend are summed as "other". */
export function pivot(rows: DailySpend[]): { data: Record<string, string | number>[]; groups: string[] } {
  const totals = new Map<string, number>();
  for (const r of rows) totals.set(r.group, (totals.get(r.group) ?? 0) + Number(r.spent_usd));
  const ranked = [...totals.entries()].sort((a, b) => b[1] - a[1]).map(([g]) => g);
  const shown = ranked.length > MAX_SERIES ? ranked.slice(0, MAX_SERIES - 1) : ranked;
  const groups = ranked.length > MAX_SERIES ? [...shown, "other"] : shown;
  const byDay = new Map<string, Record<string, string | number>>();
  for (const r of rows) {
    const day = byDay.get(r.day) ?? { day: r.day };
    const group = shown.includes(r.group) ? r.group : "other";
    day[group] = Number(day[group] ?? 0) + Number(r.spent_usd);
    byDay.set(r.day, day);
  }
  return { data: [...byDay.values()].sort((a, b) => String(a.day).localeCompare(String(b.day))), groups };
}

/** Axis labels: "$0", "$0.005", "$12": as many decimals as the value needs, up to 4. */
export function axisUsd(value: number): string {
  return "$" + Number(value.toFixed(4)).toLocaleString("en-US", { maximumFractionDigits: 4 });
}

export function SpendChart({ rows }: { rows: DailySpend[] }) {
  const { data, groups } = pivot(rows);
  if (data.length === 0) return <p className="px-5 py-10 text-center text-sm text-muted">No spend in this period.</p>;
  return (
    <div className="h-72 px-2 py-4" role="img" aria-label="Daily spend">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ left: 8, right: 16 }}>
          <CartesianGrid vertical={false} stroke="var(--color-border)" />
          <XAxis dataKey="day" tick={{ fill: "var(--color-muted)", fontSize: 12 }} tickLine={false} axisLine={false} />
          <YAxis
            tickFormatter={axisUsd}
            tick={{ fill: "var(--color-muted)", fontSize: 12 }}
            tickLine={false}
            axisLine={false}
            width={80}
          />
          <Tooltip
            formatter={(value) => usd(Number(value))}
            contentStyle={{ background: "var(--color-surface)", border: "1px solid var(--color-border)", borderRadius: 8 }}
            cursor={{ fill: "var(--color-surface-2)" }}
          />
          <Legend wrapperStyle={{ fontSize: 12 }} />
          {groups.map((group, i) => (
            <Bar key={group} dataKey={group} stackId="spend" fill={COLORS[i % COLORS.length]} maxBarSize={40} />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
