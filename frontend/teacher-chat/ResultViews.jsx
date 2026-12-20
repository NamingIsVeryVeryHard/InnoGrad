import React from "react";
import { useLocalControls } from "./local-controls.js";
import BarComparison from "./BarComparison.jsx";
import RecordSearch from "./RecordSearch.jsx";
import { assistantText, resultValue, labelFor } from "./field-labels.js";
import { groupAction, metricAction } from "./answer.js";
import {
  CountLink,
  FilterChips,
  Pagination,
  submissionLabels,
  Portrait,
  RecordLink,
  materialNames,
  SafeLink,
} from "./ResultBlocks.jsx";

const ResultChart = React.lazy(() => import("./ResultChart.jsx"));

function DataTable({ node, onOpen, drill }) {
  const { rows, fields, result } = node;
  const withMaterials = rows.some(
    (row) =>
      row.links?.submission_url &&
      !fields.some((field) => materialNames.has(field) && row[field]),
  );
  const labels = submissionLabels(rows);
  const records =
    rows.some((row) => row.item_kind) &&
    (fields.length > 2 || withMaterials || labels.size > 0);
  const heading = (key) => labelFor(key, result.applied_query?.domain);
  return (
    <div
      className={records ? "answer-table record-table" : "answer-table"}
      tabIndex={0}
      role="region"
      aria-label="查询明细"
    >
      <table aria-label="查询明细">
        <thead>
          <tr>
            {fields.map((key) => (
              <th key={key} scope="col">
                {heading(key)}
              </th>
            ))}
            {withMaterials && <th scope="col">材料</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              {fields.map((key) => {
                const value = resultValue(key, row[key]);
                const count = key === "student_count" || key === "record_count";
                return (
                  <td
                    key={key}
                    data-label={heading(key)}
                    className={
                      materialNames.has(key) ? "record-title" : undefined
                    }
                  >
                    {count ? (
                      <CountLink
                        action={groupAction(row, key)}
                        label={`${row.groupLabel} · ${heading(key)} ${value}`}
                        drill={drill}
                      >
                        {value}
                      </CountLink>
                    ) : (
                      <RecordLink
                        item={row}
                        field={key}
                        submissionLabel={
                          materialNames.has(key)
                            ? labels.get(row.submission_id)
                            : undefined
                        }
                        onOpen={row[key] ? onOpen : undefined}
                      >
                        {value}
                      </RecordLink>
                    )}
                  </td>
                );
              })}
              {withMaterials && (
                <td data-label="材料">
                  <SafeLink
                    type="submission"
                    url={row.links?.submission_url}
                    expectedId={row.submission_id ?? row.application_id}
                    versionId={row.version_id ?? row.source_ids?.[0]}
                    onOpen={onOpen}
                  >
                    材料详情
                  </SafeLink>
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ResultView({
  node,
  context,
  region,
  onDrilldown,
  onOpen,
  renderEvidence,
  detailFor,
}) {
  const { result, component, card } = node;
  const drill = (action) => onDrilldown(result.query_run_id, action);
  switch (component) {
    case "Evidence":
      return renderEvidence(region, node.run);
    case "Filters":
      return (
        <FilterChips
          query={result.applied_query}
          items={result.items}
          basis={result.applied_query.basis}
          names={
            new Map(
              result.items.map((item) => [item.student_id, item.student_name]),
            )
          }
          onDrilldown={drill}
        />
      );
    case "Pagination":
      return <Pagination result={result} onDrilldown={onDrilldown} />;
    case "Metric":
      return (
        <div className="bound-metric">
          <span>{card.label}</span>
          <strong>
            <CountLink
              action={metricAction(card)}
              people={card.unit === "人"}
              label={`${card.label} ${card.value}${card.unit}`}
              drill={drill}
            >
              {card.value}
            </CountLink>
          </strong>{" "}
          {card.unit}
        </div>
      );
    case "Drilldown":
      return (
        <button
          type="button"
          className="agent-link"
          onClick={() => drill(metricAction(card))}
        >
          查看明细 · {card.label}
        </button>
      );
    case "Portrait":
      return (
        <Portrait
          portrait={result.portrait}
          sources={result.sources ?? []}
          onOpen={onOpen}
        />
      );
    case "RecordSearch":
      return <RecordSearch context={context} node={node} onOpen={onOpen} />;
    case "DataTable":
      return <DataTable node={node} onOpen={onOpen} drill={drill} />;
    case "CompareBars":
      return (
        <BarComparison
          title={node.title}
          rows={node.rows}
          unit={node.unit}
          onSelect={(row) => onDrilldown(row.runId, row.action)}
          detailFor={detailFor}
        />
      );
    default:
      return <ResultChart node={node} drill={drill} detailFor={detailFor} />;
  }
}

export function Tabs({ node, children, context }) {
  const id = React.useId();
  const title = assistantText(node.text);
  const [{ selected = 0 }, run] = useLocalControls(context);
  const active = selected < children.length ? selected : 0;
  function navigate(event, index) {
    const next = {
      ArrowRight: (index + 1) % children.length,
      ArrowLeft: (index + children.length - 1) % children.length,
      Home: 0,
      End: children.length - 1,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    run("selectTab", { index: next });
    event.currentTarget.parentElement.children[next].focus();
  }
  return (
    <div data-component="Tabs">
      {title && <h3>{title}</h3>}
      <div role="tablist" aria-label={title || "查询视图"}>
        {node.children.map((child, index) => (
          <button
            key={index}
            id={`${id}-tab-${index}`}
            type="button"
            role="tab"
            aria-selected={active === index}
            tabIndex={active === index ? 0 : -1}
            aria-controls={`${id}-panel-${index}`}
            onClick={() => run("selectTab", { index })}
            onKeyDown={(event) => navigate(event, index)}
          >
            {assistantText(child.text) || `视图 ${index + 1}`}
          </button>
        ))}
      </div>
      {children.map((child, index) => (
        <div
          key={child.key}
          role="tabpanel"
          id={`${id}-panel-${index}`}
          aria-labelledby={`${id}-tab-${index}`}
          hidden={active !== index}
        >
          {child}
        </div>
      ))}
    </div>
  );
}
