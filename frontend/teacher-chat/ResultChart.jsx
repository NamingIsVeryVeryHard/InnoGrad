import React, { useEffect, useEffectEvent, useMemo, useRef } from "react";
import Chart from "chart.js/auto";
import { formatValue, labelFor } from "./field-labels.js";
import { chartTypes } from "./answer.js";

const colors = [
  "#a63c55",
  "#4476a0",
  "#df9e48",
  "#2a847e",
  "#7961a2",
  "#637487",
];

export default function ResultChart({ node, drill }) {
  const { result, component, dimension, measure } = node;
  const type = chartTypes[component];
  const unit =
    measure === "student_count"
      ? "人"
      : result.applied_query?.domain === "scholarship"
        ? "份"
        : "条";
  const title = [
    dimension && labelFor(dimension, result.applied_query?.domain),
    labelFor(measure),
  ]
    .filter(Boolean)
    .join(" · ");
  const rows = useMemo(
    () =>
      result.summary.breakdown.map((row) => ({
        ...row,
        label: Object.keys(row.group_key)
          .sort((a, b) => Number(b === dimension) - Number(a === dimension))
          .map((key) => formatValue(row.group_key[key]))
          .join(" / "),
      })),
    [result, dimension],
  );
  const select = (row) =>
    row?.drilldown_patch && drill(row.drilldown_patch, row.label);
  const clicked = useEffectEvent(select);
  const canvas = useRef(null);
  useEffect(() => {
    const chart = new Chart(canvas.current, {
      type,
      data: {
        labels: rows.map((row) => row.label),
        datasets: [
          {
            label: title,
            data: rows.map((row) => row[measure]),
            backgroundColor: type === "doughnut" ? colors : colors[0],
            borderColor: type === "line" ? colors[0] : "white",
            borderWidth: type === "bar" ? 0 : 2,
            maxBarThickness: 14,
            borderRadius: 4,
          },
        ],
      },
      options: {
        indexAxis: type === "bar" ? "y" : "x",
        interaction:
          type === "bar" ? { mode: "index", axis: "y", intersect: false } : {},
        animation: false,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: { enabled: type !== "bar" },
        },
        scales:
          type === "doughnut"
            ? {}
            : type === "bar"
              ? {
                  x: { display: false, beginAtZero: true },
                  y: { display: false, offset: true },
                }
              : {
                  y: {
                    beginAtZero: true,
                    ticks: { precision: 0 },
                    grid: { color: "#ececf1" },
                    border: { display: false },
                  },
                  x: { grid: { display: false }, ticks: { maxRotation: 0 } },
                },
        onClick(_, [point]) {
          if (point) clicked(rows[point.index]);
        },
      },
    });
    return () => chart.destroy();
  }, [type, rows, measure, title]);
  const plot = (
    <div className="teacher-chart">
      <canvas ref={canvas} role="img" aria-label={title} />
    </div>
  );
  if (type === "bar")
    return (
      <div
        className="bar-comparison"
        style={{ gridTemplateRows: `repeat(${rows.length}, 44px)` }}
      >
        {plot}
        {rows.map((row, index) => (
          <div className="bar-row" key={index} style={{ gridRow: index + 1 }}>
            <button
              type="button"
              title={row.label}
              aria-label={`${row.label} ${row[measure]}${unit}`}
              disabled={!row.drilldown_patch}
              onClick={() => select(row)}
            >
              <span>{row.label}</span>
            </button>
            <strong aria-hidden="true">
              {row[measure]}
              {unit}
            </strong>
          </div>
        ))}
      </div>
    );
  return (
    <>
      {plot}
      <div className="breakdown-pills">
        {rows.map((row, index) => (
          <button
            key={index}
            type="button"
            className="breakdown-pill"
            disabled={!row.drilldown_patch}
            onClick={() => select(row)}
          >
            <span
              aria-hidden="true"
              style={{
                color:
                  type === "line" ? colors[0] : colors[index % colors.length],
              }}
            >
              ●{" "}
            </span>
            {row.label} {row[measure]}
            {unit}
          </button>
        ))}
      </div>
    </>
  );
}
