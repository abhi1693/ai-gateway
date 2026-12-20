"use client";
import { useLayoutEffect, useRef, useState } from "react";

export type Series = {
  label: string;
  values: (number | null)[];
  color?: number;
};

export function seriesColor(index: number) {
  return "var(--series-" + (index % 9) + ")";
}

export function Sparkline({ values }: { values: (number | null)[] }) {
  const maximum = Math.max(...values.map((v) => v ?? 0), 1e-10);
  const points = values
    .map((v, i) =>
      [
        (i * 90) / Math.max(1, values.length - 1),
        29 - (27 * (v ?? 0)) / maximum,
      ].join(","),
    )
    .join(" ");
  return (
    <svg className="spark" viewBox="0 0 90 32" aria-hidden>
      <polyline
        points={points}
        stroke="currentColor"
        fill="none"
        strokeWidth={1.5}
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
}

function useChartTooltip(index: number | null) {
  const interval = useRef<HTMLDivElement>(null);
  const tooltip = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const anchor = interval.current;
    const tip = tooltip.current;
    const plot = tip?.parentElement;
    const chart = plot?.parentElement;
    if (!anchor || !tip || !plot || !chart) return;

    const place = () => {
      const bar = anchor.getBoundingClientRect();
      const visible = bar.bottom > 0 && bar.top < window.innerHeight;
      tip.style.visibility = visible ? "visible" : "hidden";
      if (!visible) return;

      const bounds = plot.getBoundingClientRect();
      const { width, height } = tip.getBoundingClientRect();
      const gap = 8;
      const right = bar.right + gap;
      const left = bar.left - gap - width;
      let x = right + width <= bounds.right ? right : left;
      let y = bar.top + (bar.height - height) / 2;

      // Above or below the bars we can also use the space over the scale.
      if (x < bounds.left) {
        const frame =
          width > bounds.width ? chart.getBoundingClientRect() : bounds;
        const centered = bar.left + (bar.width - width) / 2;
        x = Math.max(frame.left, Math.min(centered, frame.right - width));
        const above = bar.top - height - gap;
        y = above >= gap ? above : bar.bottom + gap;
      }
      y = Math.max(gap, Math.min(y, window.innerHeight - height - gap));
      tip.style.left = x - bounds.left + "px";
      tip.style.top = y - bounds.top + "px";
    };

    place();
    const observer = new ResizeObserver(place);
    observer.observe(plot);
    observer.observe(anchor);
    observer.observe(tip);
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
    };
  }, [index]);

  return { interval, tooltip };
}

/** A zero-based, stacked plot. The same interval data is available by mouse, touch and keyboard. */
export function UsageChart({
  name,
  labels,
  fullLabels,
  series,
  format,
  showLegend = true,
  monetary = false,
}: {
  name: string;
  labels: string[];
  fullLabels: string[];
  series: Series[];
  format: (n: number) => string;
  showLegend?: boolean;
  monetary?: boolean;
}) {
  const [active, setActive] = useState<number | null>(null);
  const heights = labels.map((_, i) =>
    series.reduce((n, s) => n + (s.values[i] ?? 0), 0),
  );
  const max = Math.max(...heights, monetary ? 0.000001 : 1);
  const power = 10 ** Math.floor(Math.log10(max));
  const ticks = monetary ? 4 : Math.min(4, max);
  const rounded = Math.ceil(max / power) * power;
  const ceiling = monetary ? rounded : Math.ceil(rounded / ticks) * ticks;
  const index = active != null && active < labels.length ? active : null;
  const { interval, tooltip } = useChartTooltip(index);
  const describe = (i: number) =>
    fullLabels[i] +
    ". " +
    series
      .map(
        (s) =>
          s.label +
          " " +
          (s.values[i] == null ? "unavailable" : format(s.values[i])),
      )
      .join(", ");
  return (
    <figure className="usage-chart" aria-label={name}>
      <div className="chart-space">
        <div className="usage-scale" aria-hidden>
          {Array.from({ length: ticks + 1 }, (_, i) => (
            <span key={i}>{format((ceiling * (ticks - i)) / ticks)}</span>
          ))}
        </div>
        <div
          className="plot-area"
          onPointerLeave={(e) => {
            if (e.pointerType !== "touch") setActive(null);
          }}
          onBlur={() => setActive(null)}
        >
          {Array.from({ length: ticks }, (_, i) => (
            <span
              className="chart-guide"
              key={i}
              style={{ top: (i * 100) / ticks + "%" }}
            />
          ))}
          {labels.map((label, i) => (
            <div
              key={i}
              className="chart-interval"
              ref={index === i ? interval : null}
              role="img"
              tabIndex={i === (index ?? 0) ? 0 : -1}
              aria-label={describe(i)}
              data-active={index === i}
              onPointerEnter={(e) => {
                if (e.pointerType !== "touch") setActive(i);
              }}
              onClick={() => setActive(i)}
              onFocus={() => setActive(i)}
              onKeyDown={(e) => {
                const step =
                  e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
                if (e.key === "Escape") setActive(null);
                if (!step) return;
                e.preventDefault();
                const sibling =
                  step === 1
                    ? e.currentTarget.nextElementSibling
                    : e.currentTarget.previousElementSibling;
                if (sibling?.classList.contains("chart-interval"))
                  (sibling as HTMLElement).focus();
              }}
            >
              {series.map((s, j) => {
                const amount = s.values[i];
                return amount ? (
                  <span
                    key={j}
                    style={{
                      height: (amount / ceiling) * 100 + "%",
                      background: seriesColor(s.color ?? j),
                    }}
                  />
                ) : null;
              })}
              {(i === labels.length - 1 ||
                i === 0 ||
                (i % Math.ceil((labels.length - 1) / 6) === 0 &&
                  labels.length - i > Math.ceil((labels.length - 1) / 10))) && (
                <small
                  className={
                    i !== 0 &&
                    i !== labels.length - 1 &&
                    i !== Math.floor(labels.length / 2)
                      ? "minor-tick"
                      : undefined
                  }
                  aria-hidden
                >
                  {label}
                </small>
              )}
            </div>
          ))}
          {index != null && (
            <div className="chart-tooltip" ref={tooltip} aria-hidden>
              <strong>{fullLabels[index]}</strong>
              {series.map((s, j) => (
                <div key={j}>
                  <i style={{ background: seriesColor(s.color ?? j) }} />
                  <span>{s.label}</span>
                  <b>
                    {s.values[index] == null ? "—" : format(s.values[index])}
                  </b>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
      {showLegend && (
        <figcaption>
          {series.map((s, i) => (
            <span key={i}>
              <i style={{ background: seriesColor(s.color ?? i) }} />
              {s.label}
            </span>
          ))}
        </figcaption>
      )}
    </figure>
  );
}
