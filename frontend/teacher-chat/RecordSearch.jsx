import React from "react";
import { useLocalControls } from "./local-controls.js";
import { resultValue, labelFor } from "./field-labels.js";
import {
  RecordLink,
  materialNames,
  submissionLabels,
} from "./ResultBlocks.jsx";

function facet(field, value) {
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}/.test(value)
    ? value.slice(0, 4) + "年"
    : String(resultValue(field, value));
}

export default function RecordSearch({ node, onOpen, context }) {
  const { fields, filters, rows, result } = node;
  const [{ query = "", choices = {}, sort = "" }, run] =
    useLocalControls(context);
  const title = fields.find((field) => materialNames.has(field)) ?? fields[0];
  const label = (key) => labelFor(key, result.applied_query.domain);
  const labels = submissionLabels(rows);
  const keyword = query.trim().toLowerCase();
  const matches = rows.filter(
    (row) =>
      filters.every(
        (field) =>
          !choices[field] || facet(field, row[field]) === choices[field],
      ) &&
      fields.some((field) =>
        String(resultValue(field, row[field])).toLowerCase().includes(keyword),
      ),
  );
  if (sort) {
    const [field, direction] = sort.split(":");
    matches.sort((a, b) => {
      if (a[field] == null || b[field] == null)
        return Number(a[field] == null) - Number(b[field] == null);
      const order = String(a[field]).localeCompare(String(b[field]), "zh-CN", {
        numeric: true,
      });
      return direction === "asc" ? order : -order;
    });
  }
  const paged = result.pagination?.has_more || result.pagination?.page > 1;
  return (
    <div className="record-search">
      <input
        type="search"
        aria-label="搜索记录"
        placeholder={`搜索${fields.slice(0, 3).map(label).join("、")}`}
        value={query}
        onChange={(event) =>
          run("searchRecords", { value: event.target.value })
        }
      />
      <div className="search-filters">
        {filters.map((field) => (
          <label key={field}>
            {label(field)}
            <select
              value={choices[field] ?? ""}
              onChange={(event) =>
                run("filterRecords", { field, value: event.target.value })
              }
            >
              <option value="">全部</option>
              {[...new Set(rows.map((row) => facet(field, row[field])))].map(
                (value) => (
                  <option key={value} value={value}>
                    {value}
                  </option>
                ),
              )}
            </select>
          </label>
        ))}
      </div>
      <div className="search-order">
        <span role="status">
          {paged ? "本页匹配" : "匹配"} {matches.length} / {rows.length} 条
        </span>
        <select
          aria-label="排序"
          value={sort}
          onChange={(event) =>
            run("sortRecords", { value: event.target.value })
          }
        >
          <option value="">默认排序</option>
          {fields.map((field) => (
            <React.Fragment key={field}>
              <option value={field + ":desc"}>{label(field)}降序</option>
              <option value={field + ":asc"}>{label(field)}升序</option>
            </React.Fragment>
          ))}
        </select>
        <button type="button" onClick={() => run("resetRecords")}>
          重置
        </button>
      </div>
      {!matches.length && <p>没有匹配的记录。</p>}
      {matches.map((row) => (
        <article key={rows.indexOf(row)}>
          <strong>
            <RecordLink
              item={row}
              field={title}
              onOpen={onOpen}
              submissionLabel={labels.get(row.submission_id)}
            >
              {resultValue(title, row[title])}
            </RecordLink>
          </strong>
          <div>
            {fields
              .filter(
                (field) =>
                  field !== title && row[field] != null && row[field] !== "",
              )
              .map((field) => (
                <span key={field} title={label(field)}>
                  <RecordLink item={row} field={field} onOpen={onOpen}>
                    {typeof row[field] === "number" && label(field) + " "}
                    {resultValue(field, row[field])}
                  </RecordLink>
                </span>
              ))}
          </div>
        </article>
      ))}
    </div>
  );
}
