import React from "react";

export default function BarComparison({
  title,
  rows,
  unit,
  onSelect,
  detailFor,
}) {
  const maximum = Math.max(1, ...rows.map((row) => row.value));
  return (
    <div className="bar-comparison" role="group" aria-label={title}>
      {rows.map((row, index) => {
        const rowUnit = row.unit ?? unit ?? "";
        const detail = row.action ? detailFor?.(row.action, row.runId) : null;
        return (
          <React.Fragment key={row.key ?? index}>
            <button
              className="bar-row"
              style={{ "--bar-width": (100 * row.value) / maximum + "%" }}
              type="button"
              title={row.label}
              aria-label={`${row.label} ${row.value}${rowUnit}`}
              aria-expanded={
                row.action && detailFor ? Boolean(detail) : undefined
              }
              disabled={!row.action}
              onClick={() => row.action && onSelect(row)}
            >
              <span>{row.label}</span>
              <strong>
                {row.value} {rowUnit}
                {row.action && <i aria-hidden="true">›</i>}
              </strong>
            </button>
            {detail}
          </React.Fragment>
        );
      })}
    </div>
  );
}
