import { percent } from "@/lib/format";
export function Utilization({ value }: { value: number }) {
  const tone = value >= 1 ? "bg-bad" : value >= 0.8 ? "bg-warn" : "bg-ok";
  return (
    <div className="flex items-center gap-2">
      <div className="h-2 flex-1 overflow-hidden rounded-full bg-surface-2" role="meter" aria-valuenow={Math.round(value * 100)} aria-valuemin={0} aria-valuemax={100} aria-label="Budget used">
        <div className={`h-full ${tone}`} style={{ width: `${Math.min(100, value * 100)}%` }} />
      </div>
      <span className="w-12 text-right text-xs tabular-nums text-muted">{percent(value, 0)}</span>
    </div>
  );
}
