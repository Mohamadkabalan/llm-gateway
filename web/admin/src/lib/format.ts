// Formatting shared by pages and tests. Money arrives as decimal strings.

export function usd(value: string | number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || value === "") return "—";
  const n = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(n)) return "—";
  const precise = n !== 0 && Math.abs(n) < 0.01;
  return n.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: precise ? 4 : digits,
    maximumFractionDigits: precise ? 6 : digits,
  });
}

export function percent(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return `${(value * 100).toFixed(digits)}%`;
}

export function ms(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return value >= 1000 ? `${(value / 1000).toFixed(2)} s` : `${Math.round(value)} ms`;
}

export function count(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : value.toLocaleString("en-US");
}

export function dateTime(value: string | null | undefined): string {
  if (!value) return "—";
  return new Date(value).toLocaleString("en-GB", {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    timeZone: "UTC",
    timeZoneName: "short",
  });
}

export function relative(value: string | null | undefined, now = Date.now()): string {
  if (!value) return "never";
  const seconds = Math.round((now - new Date(value).getTime()) / 1000);
  if (seconds < 60) return `${Math.max(0, seconds)}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return `${Math.floor(seconds / 86400)}d ago`;
}

/** A Grafana Explore link that opens a trace in Tempo. */
export function traceUrl(grafana: string | null | undefined, traceId: string, at: string): string | null {
  if (!grafana) return null;
  const t = new Date(at).getTime();
  const pane = {
    datasource: "tempo",
    queries: [
      { refId: "A", datasource: { type: "tempo", uid: "tempo" }, queryType: "traceql", query: traceId },
    ],
    range: { from: String(t - 15 * 60_000), to: String(t + 15 * 60_000) },
  };
  const panes = encodeURIComponent(JSON.stringify({ trace: pane }));
  return `${grafana}/explore?schemaVersion=1&orgId=1&panes=${panes}`;
}

/** "25" → 25, "" → null: for optional numeric form fields. */
export function optionalNumber(raw: FormDataEntryValue | null): number | null {
  if (raw === null) return null;
  const text = String(raw).trim();
  if (text === "") return null;
  const n = Number(text);
  if (!Number.isFinite(n)) throw new Error(`not a number: ${text}`);
  return n;
}

export function optionalText(raw: FormDataEntryValue | null): string | null {
  const text = raw === null ? "" : String(raw).trim();
  return text === "" ? null : text;
}

export function list(raw: FormDataEntryValue | null): string[] {
  return String(raw ?? "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}
