import React, { useEffect, useEffectEvent, useMemo, useRef } from "react";
import Chart from "chart.js/auto";
import { formatValue, labelFor } from "./field-labels.js";
import { chartTypes } from "./answer.js";

const colors = [
  "#96233a",
  "#27746e",
  "#b77b27",
  "#48649d",
  "#895b93",
  "#627a38",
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
            backgroundColor: type === "line" ? colors[0] : colors,
            borderColor: type === "line" ? colors[0] : "white",
            maxBarThickness: 18,
            borderRadius: 3,
          },
        ],
      },
      options: {
        indexAxis: type === "bar" ? "y" : "x",
        animation: false,
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales:
          type === "doughnut"
            ? {}
            : {
                [type === "bar" ? "x" : "y"]: {
                  beginAtZero: true,
                  ticks: { precision: 0 },
                },
                [type === "bar" ? "y" : "x"]: { grid: { display: false } },
              },
        onClick(_, [point]) {
          if (point) clicked(rows[point.index]);
        },
      },
    });
    return () => chart.destroy();
  }, [type, rows, measure, title]);
  return (
    <>
      <div className="chart-title">{title}</div>
      <div className="teacher-chart">
        <canvas ref={canvas} role="img" aria-label={title} />
      </div>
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
