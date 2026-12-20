import type { QuerySpec, ResultEnvelope, SurfaceAction } from "./query.ts";
import { groupAction, metricAction } from "./answer.js";
import { groupValue, formatValue } from "./field-labels.js";

export const publicationDates = {
  submitted: "submission_date",
  accepted: "acceptance_date",
  published: "publication_date",
};
type Summary = ResultEnvelope["summary"];
type Drill = (action: SurfaceAction) => void;

export function MetricStrip({
  metrics = [],
  status,
  onDrilldown,
}: {
  metrics?: Summary["metrics"];
  status?: string;
  onDrilldown: Drill;
}) {
  const visible = metrics.filter(({ value }) => value > 0);
  const cards = visible.filter(({ key, value }) => {
    if (!status || !["paper_record_count", "paper_student_count"].includes(key))
      return true;
    const specific = key.replace("paper_", `paper_${status}_`);
    return !visible.some(
      (metric) => metric.key === specific && metric.value === value,
    );
  });
  if (!visible.length) return null;
  return (
    <div className="kpi-strip">
      {cards.map((item) => (
        <button
          key={item.key ?? item.label}
          type="button"
          className="kpi"
          disabled={!item.drilldown_patch}
          title={
            item.drilldown_patch
              ? item.unit === "人"
                ? "查看学生名单"
                : "查看记录明细"
              : undefined
          }
          onClick={() => onDrilldown({ metric: item.key })}
        >
          <strong>
            {item.value}
            <small>{item.unit}</small>
          </strong>
          <span>{item.label}</span>
        </button>
      ))}
    </div>
  );
}

export function publicationBreakdown(result: ResultEnvelope, query: QuerySpec) {
  if (result.summary?.breakdown?.length) return result.summary.breakdown;
  if (query?.domain !== "paper" || query.operation !== "list") return [];

  const metrics = new Map(
    (result.summary?.metrics ?? []).map((metric) => [metric.key, metric]),
  );
  return Object.keys(publicationDates).flatMap((status) => {
    const recordMetric = metrics.get(`paper_${status}_record_count`);
    const studentMetric = metrics.get(`paper_${status}_student_count`);
    if (!recordMetric?.value || !studentMetric?.value) return [];
    return [
      {
        label: status,
        record_count: recordMetric.value,
        student_count: studentMetric.value,
        recordAction: metricAction(recordMetric),
        studentAction: metricAction(studentMetric),
      },
    ];
  });
}

export function Breakdown({
  rows,
  onDrilldown,
  unit,
}: {
  rows: ReturnType<typeof publicationBreakdown>;
  onDrilldown: Drill;
  unit: string;
}) {
  const visible = rows
    .filter((row) => row.record_count > 0)
    .map((row) => ({
      ...row,
      displayLabel:
        "group_key" in row && row.group_key.task_id !== undefined
          ? groupValue(row, "task_id")
          : (row.label ?? "").split(" / ").map(formatValue).join(" / "),
    }));
  if (!visible.length) return null;
  return (
    <div className="breakdown">
      <div className="breakdown-bar" aria-hidden="true">
        {visible.map((row) => (
          <span
            key={"group_key" in row ? JSON.stringify(row.group_key) : row.label}
            className="breakdown-segment"
            style={{ flex: `${row.record_count} 1 0` }}
            title={`${row.displayLabel} ${row.record_count}${unit}`}
          />
        ))}
      </div>
      <div className="breakdown-pills" aria-label="查询结果分布">
        {visible.map((row) => {
          const records =
            "group_key" in row
              ? groupAction(row, "record_count")
              : row.recordAction;
          const students =
            "group_key" in row
              ? groupAction(row, "student_count")
              : row.studentAction;
          return (
            <span
              className="breakdown-pill group-counts"
              key={
                "group_key" in row ? JSON.stringify(row.group_key) : row.label
              }
            >
              <button
                type="button"
                disabled={!records}
                onClick={() => records && onDrilldown(records)}
              >
                {row.displayLabel} {row.record_count}
                {unit}
              </button>
              {" · "}
              <button
                type="button"
                disabled={!students}
                aria-label={`${row.displayLabel} ${row.student_count}人，查看学生名单`}
                onClick={() => students && onDrilldown(students)}
              >
                {row.student_count}人
              </button>
            </span>
          );
        })}
      </div>
    </div>
  );
}
