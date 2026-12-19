import React, { useEffect, useEffectEvent, useMemo, useRef } from "react";
import Chart from "chart.js/auto";
import BarComparison from "./BarComparison.jsx";
import { groupValue, labelFor } from "./field-labels.js";
import { chartTypes, groupAction } from "./answer.js";

const colors = [
  "#257b78",
  "#b05765",
  "#d59a43",
  "#526b91",
  "#979ca2",
  "#816890",
];

export default function ResultChart({ node, drill, detailFor }) {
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
    labelFor(measure, result.applied_query?.domain),
  ]
    .filter(Boolean)
    .join(" · ");
  const rows = useMemo(
    () =>
      result.summary.breakdown.map((row) => ({
        value: row[measure],
        action: groupAction(row, measure),
        label: Object.keys(row.group_key)
          .sort((a, b) => Number(b === dimension) - Number(a === dimension))
          .map((key) => groupValue(row, key))
          .join(" / "),
      })),
    [result, dimension, measure],
  );
  const total = rows.reduce((sum, row) => sum + row.value, 0);
  const shares = type === "doughnut" && measure === "record_count" && total > 0;
  const select = (row) => row?.action && drill(row.action);
  const clicked = useEffectEvent(select);
  const canvas = useRef(null);
  useEffect(() => {
    if (type === "bar") return;
    const chart = new Chart(canvas.current, {
      type,
      data: {
        labels: rows.map((row) => row.label),
        datasets: [
          {
            label: title,
            data: rows.map((row) => row.value),
            backgroundColor: type === "doughnut" ? colors : colors[0],
            borderColor: type === "line" ? colors[0] : "white",
            borderWidth: type === "line" ? 2 : 0,
          },
        ],
      },
      options: {
        ...(type === "doughnut" && { cutout: "70%" }),
        animation: false,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
        },
        scales:
          type === "doughnut"
            ? {}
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
  }, [type, rows, title]);
  const plot = (
    <div className="teacher-chart">
      <canvas ref={canvas} role="img" aria-label={title} />
    </div>
  );
  if (type === "bar") {
    return (
      <BarComparison
        title={title}
        rows={rows}
        unit={unit}
        onSelect={select}
        detailFor={detailFor}
      />
    );
  }
  return (
    <>
      <div className="chart-plot">
        {plot}
        {shares && (
          <div className="chart-total">
            <strong>{total}</strong>记录数
          </div>
        )}
      </div>
      <div className="breakdown-pills">
        {rows.map((row, index) => (
          <button
            key={index}
            type="button"
            className="breakdown-pill"
            disabled={!row.action}
            onClick={() => select(row)}
          >
            <i
              aria-hidden="true"
              style={{
                backgroundColor:
                  type === "line" ? colors[0] : colors[index % colors.length],
              }}
            />
            <span>{row.label}</span>
            <strong>
              {row.value}
              {unit}
            </strong>
            {shares && <small>{((100 * row.value) / total).toFixed(1)}%</small>}
          </button>
        ))}
      </div>
    </>
  );
}
