"""Small, dependency-free SVG line charts for the measurement reports.

The charts are committed next to the docs, so they are plain SVG with an embedded
stylesheet: light colours by default, dark ones under ``prefers-color-scheme: dark``
(which GitHub honours for images). Series colours are the first two slots of a
validated categorical palette (blue, orange); text uses text inks, never series colours,
and every series is named in a legend and labelled at its line end.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from html import escape

WIDTH, PANEL_HEIGHT = 880, 250
LEFT, RIGHT, TOP, BOTTOM = 64, 150, 58, 44

_STYLE = """
<style>
  .bg { fill: #ffffff; }
  .ink { fill: #191919; font: 600 15px system-ui, -apple-system, 'Segoe UI', sans-serif; }
  .ink2 { fill: #666666; font: 12px system-ui, -apple-system, 'Segoe UI', sans-serif; }
  .tick { fill: #666666; font: 11px system-ui, -apple-system, 'Segoe UI', sans-serif; }
  .grid { stroke: #e6e6e6; stroke-width: 1; }
  .axis { stroke: #b3b3b3; stroke-width: 1; }
  .band { fill: #191919; fill-opacity: 0.06; }
  .s1 { stroke: #257de0; } .f1 { fill: #257de0; }
  .s2 { stroke: #f47230; } .f2 { fill: #f47230; }
  .open { fill: #ec4647; } .half { fill: #f2a600; }
  .line { fill: none; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
  @media (prefers-color-scheme: dark) {
    .bg { fill: #191919; }
    .ink { fill: #efefef; }
    .ink2, .tick { fill: #9c9c9c; }
    .grid { stroke: #2e2e2e; }
    .axis { stroke: #555555; }
    .band { fill: #efefef; fill-opacity: 0.08; }
    .s1 { stroke: #338ced; } .f1 { fill: #338ced; }
    .s2 { stroke: #e76624; } .f2 { fill: #e76624; }
    .open { fill: #eb6263; } .half { fill: #d28e05; }
  }
</style>
"""


@dataclass
class Series:
    name: str
    slot: int  # 1 or 2: the palette slot, fixed per entity across charts
    points: list[tuple[float, float | None]]  # (x, y); None leaves a gap


@dataclass
class Band:
    start: float
    end: float
    label: str


@dataclass
class Strip:
    """A thin state strip under the plot: (start, end, css class) segments."""

    label: str
    segments: list[tuple[float, float, str]] = field(default_factory=list)


@dataclass
class Panel:
    title: str
    subtitle: str
    y_max: float
    y_format: Callable[[float], str]
    series: list[Series]
    y_ticks: int = 5


def render(
    panels: Sequence[Panel],
    *,
    x_max: float,
    x_label: str,
    bands: Sequence[Band] = (),
    strip: Strip | None = None,
    description: str = "",
) -> str:
    strip_height = 26 if strip else 0
    height = len(panels) * (PANEL_HEIGHT + strip_height)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" '
        f'width="{WIDTH}" height="{height}" role="img" aria-label="{escape(description)}">',
        f"<title>{escape(description)}</title>",
        _STYLE,
        f'<rect class="bg" x="0" y="0" width="{WIDTH}" height="{height}"/>',
    ]
    for index, panel in enumerate(panels):
        top = index * (PANEL_HEIGHT + strip_height)
        parts.append(
            _panel(
                panel,
                top,
                x_max=x_max,
                x_label=x_label,
                bands=bands,
                strip=strip if index == 0 else None,
            )
        )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def _panel(
    panel: Panel,
    top: float,
    *,
    x_max: float,
    x_label: str,
    bands: Sequence[Band],
    strip: Strip | None,
) -> str:
    plot_w = WIDTH - LEFT - RIGHT
    plot_h = PANEL_HEIGHT - TOP - BOTTOM
    y0 = top + TOP

    def sx(x: float) -> float:
        return LEFT + plot_w * min(max(x, 0.0), x_max) / x_max

    def sy(y: float) -> float:
        return y0 + plot_h * (1 - min(max(y, 0.0), panel.y_max) / panel.y_max)

    out = [
        f'<text class="ink" x="{LEFT}" y="{top + 24}">{escape(panel.title)}</text>',
        f'<text class="ink2" x="{LEFT}" y="{top + 42}">{escape(panel.subtitle)}</text>',
    ]
    for band in bands:
        x1, x2 = sx(band.start), sx(band.end)
        out.append(
            f'<rect class="band" x="{x1:.1f}" y="{y0}" width="{x2 - x1:.1f}" height="{plot_h}"/>'
        )
        out.append(
            f'<text class="tick" x="{(x1 + x2) / 2:.1f}" y="{y0 + 14}" '
            f'text-anchor="middle">{escape(band.label)}</text>'
        )
    for i in range(panel.y_ticks + 1):
        value = panel.y_max * i / panel.y_ticks
        y = sy(value)
        out.append(
            f'<line class="grid" x1="{LEFT}" x2="{LEFT + plot_w}" y1="{y:.1f}" y2="{y:.1f}"/>'
        )
        out.append(
            f'<text class="tick" x="{LEFT - 8}" y="{y + 4:.1f}" text-anchor="end">'
            f"{escape(panel.y_format(value))}</text>"
        )
    step = _nice_step(x_max)
    x = 0.0
    while x <= x_max + 1e-9:
        out.append(
            f'<text class="tick" x="{sx(x):.1f}" y="{y0 + plot_h + 18}" '
            f'text-anchor="middle">{x:g}</text>'
        )
        x += step
    baseline = y0 + plot_h
    out.append(
        f'<line class="axis" x1="{LEFT}" x2="{LEFT + plot_w}" y1="{baseline}" y2="{baseline}"/>'
    )
    out.append(
        f'<text class="tick" x="{LEFT + plot_w}" y="{y0 + plot_h + 34}" '
        f'text-anchor="end">{escape(x_label)}</text>'
    )
    ends = []
    for series in panel.series:
        lines, end = _line(series, sx, sy)
        out.extend(lines)
        if end is not None:
            ends.append((end, series))
    out.extend(_end_labels(ends, LEFT + plot_w + 8, y0, y0 + plot_h))
    out.extend(_legend(panel.series, top, LEFT + plot_w))
    if strip is not None:
        out.extend(_strip(strip, y0 + plot_h + BOTTOM - 4, sx))
    return "\n".join(out)


def _line(
    series: Series, sx: Callable[[float], float], sy: Callable[[float], float]
) -> tuple[list[str], float | None]:
    """The polyline(s) and the screen y of the series' last point."""
    runs: list[list[str]] = [[]]
    last: tuple[float, float] | None = None
    for x, y in series.points:
        if y is None:
            runs.append([])
            continue
        runs[-1].append(f"{sx(x):.1f},{sy(y):.1f}")
        last = (x, y)
    out = [
        f'<polyline class="line s{series.slot}" points="{" ".join(run)}"/>' for run in runs if run
    ]
    return out, None if last is None else sy(last[1])


def _end_labels(ends: list[tuple[float, Series]], x: float, low: float, high: float) -> list[str]:
    """Direct labels in the right margin at each line's final height, pushed apart so
    two lines that end together still get readable labels."""
    gap = 14.0
    placed: list[tuple[float, Series]] = []
    for end, series in sorted(ends, key=lambda item: item[0]):
        y = max(end, low + 4)
        if placed and y - placed[-1][0] < gap:
            y = placed[-1][0] + gap
        placed.append((min(y, high + gap), series))
    out = []
    for y, series in placed:
        out.append(
            f'<rect class="f{series.slot}" x="{x}" y="{y - 2:.1f}" width="10" height="4" rx="2"/>'
        )
        out.append(f'<text class="tick" x="{x + 14}" y="{y + 4:.1f}">{escape(series.name)}</text>')
    return out


def _legend(series: list[Series], top: float, right: float) -> list[str]:
    """One row on the title line, right-aligned to the plot (widths estimated)."""
    out = []
    x = right
    for item in reversed(series):
        x -= 20 + 6.5 * len(item.name)
        out.append(
            f'<rect class="f{item.slot}" x="{x:.1f}" y="{top + 17}" width="14" height="4" rx="2"/>'
        )
        out.append(f'<text class="tick" x="{x + 18:.1f}" y="{top + 23}">{escape(item.name)}</text>')
        x -= 14
    return out


def _strip(strip: Strip, y: float, sx: Callable[[float], float]) -> list[str]:
    label = escape(strip.label)
    out = [f'<text class="tick" x="{LEFT - 8}" y="{y + 12}" text-anchor="end">{label}</text>']
    for start, end, css in strip.segments:
        out.append(
            f'<rect class="{css}" x="{sx(start):.1f}" y="{y + 3}" '
            f'width="{max(sx(end) - sx(start), 1):.1f}" height="10" rx="2"/>'
        )
    out.append(
        f'<text class="tick" x="{WIDTH - RIGHT + 14}" y="{y + 12}">'
        '<tspan class="open">■</tspan> open <tspan class="half">■</tspan> half-open</text>'
    )
    return out


def _nice_step(span: float) -> float:
    for step in (10, 20, 30, 60, 120, 300, 600):
        if span / step <= 12:
            return float(step)
    return span / 10
