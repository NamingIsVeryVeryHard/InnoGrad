import type { QuerySpec, ResultEnvelope, SurfaceAction } from "./query.ts";
import {
  applicationFilterLabels,
  formatDate,
  formatValue,
  labelFor,
  resultValue,
} from "./field-labels.js";

function filterValue(filter: QuerySpec["filters"][number]) {
  if (filter.field !== "year") return resultValue(filter.field, filter.value);
  const values = Array.isArray(filter.value) ? filter.value : [filter.value];
  return values
    .map((value) => `${String(value).replace(/[级年]$/, "")}级`)
    .join("、");
}

function rangeText(range: QuerySpec["time_range"]) {
  if (!range?.from || !range.to) return "";
  if (
    /^\d{4}-01-01$/.test(range.from) &&
    range.to === `${range.from.slice(0, 4)}-12-31`
  ) {
    return `${range.from.slice(0, 4)}年`;
  }
  if (range.from === range.to) return formatDate(range.from);
  return `${formatDate(range.from)}至${formatDate(range.to)}`;
}

export function titleFromQuery(
  query: QuerySpec | null | undefined,
  fallback = "查询结果",
) {
  const filters = query?.filters ?? [];
  const period = rangeText(query?.time_range);
  const parts = period ? [period] : [];
  for (const filter of filters) {
    if (
      ["year", "degree", "publication_status", "review_status"].includes(
        filter.field,
      )
    ) {
      parts.push(filterValue(filter));
    }
    if (filter.field === "student_name")
      parts.push(
        `${filterValue(filter)}的${query?.domain === "paper" ? "论文" : labelFor(query?.domain, undefined) || "查询结果"}`,
      );
  }
  if (query?.domain === "scholarship")
    parts.push(
      query.distinct_subject === "applicant" ? "申请学生" : "奖学金申请",
      ...applicationFilterLabels(query),
    );
  if (query?.distinct_subject === "student" && query.operation === "list")
    parts.push("学生名单");
  return parts.join(" · ") || fallback;
}

export function FilterChips({
  query,
  basis,
  names,
  items,
  onDrilldown,
}: {
  query: QuerySpec;
  basis?: string;
  names: Map<string, string>;
  items: ResultEnvelope["items"];
  onDrilldown: (action: SurfaceAction) => void;
}) {
  const filters = query?.filters ?? [];
  const period = rangeText(query?.time_range);
  const applicationLabels = applicationFilterLabels(query, items);
  const fields =
    query?.domain === "scholarship"
      ? Object.keys(query.application_filters ?? {})
      : [];
  if (!filters.length && !applicationLabels.length && !period && !basis)
    return null;
  return (
    <div className="filter-chips" aria-label="当前筛选条件">
      {period ? (
        <button
          type="button"
          className="filter-chip"
          onClick={() => onDrilldown({ clear_time_range: true })}
        >
          {query.time_range?.field === "application_date" && "申请日期："}
          {period} <span aria-hidden="true">×</span>
        </button>
      ) : null}
      {filters.map((filter) => {
        const field = filter.field;
        const selected = Array.isArray(filter.value)
          ? filter.value
          : [filter.value];
        const label =
          field === "student_id" ? "学生" : labelFor(field, query.domain);
        const value =
          field === "student_id"
            ? selected
                .map((id) => names.get(String(id)) || "指定学生")
                .join("、")
            : filterValue(filter);
        const text = [
          "year",
          "degree",
          "publication_status",
          "review_status",
        ].includes(field)
          ? value
          : `${label}：${value}`;
        return (
          <button
            key={field}
            type="button"
            className="filter-chip"
            onClick={() => onDrilldown({ remove_filter: field })}
          >
            {text} <span aria-hidden="true">×</span>
          </button>
        );
      })}
      {applicationLabels.map((label, index) => {
        const field = fields[index];
        return field ? (
          <button
            key={field}
            type="button"
            className="filter-chip"
            onClick={() => onDrilldown({ remove_filter: field })}
          >
            {label} <span aria-hidden="true">×</span>
          </button>
        ) : (
          <span key={label} className="filter-chip">
            {label}
          </span>
        );
      })}
      {basis ? <span className="basis-chip">{formatValue(basis)}</span> : null}
    </div>
  );
}

export function publicationFilter(query: QuerySpec | undefined) {
  return query?.filters?.find(
    ({ field, operator }) =>
      field === "publication_status" && operator === "eq",
  )?.value;
}

export function Pagination({
  result,
  onDrilldown,
}: {
  result: ResultEnvelope;
  onDrilldown: (runId: string, action: SurfaceAction) => void;
}) {
  if (!result.pagination) return null;
  const { page, has_more } = result.pagination;
  const pages: [string, number][] = [];
  if (page > 1) pages.push(["上一页", page - 1]);
  if (has_more && page < 500) pages.push(["下一页", page + 1]);
  if (!pages.length) return null;
  return (
    <div className="follow-ups">
      {pages.map(([label, target]) => (
        <button
          type="button"
          key={label}
          onClick={() => onDrilldown(result.query_run_id, { page: target })}
        >
          {label}
        </button>
      ))}
    </div>
  );
}
