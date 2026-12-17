import React, { createContext, useContext, useMemo } from "react";
import { A2uiSurface, createComponentImplementation } from "@a2ui/react/v0_9";
import { Catalog, MessageProcessor } from "@a2ui/web_core";
import { z } from "zod";
import { formatValue, labelFor } from "./field-labels.js";
import { layouts, literals, chartTypes, resultViews } from "./answer.js";
import { Evidence, Portrait, SafeLink } from "./ResultBlocks.jsx";

const ResultChart = React.lazy(() => import("./ResultChart.jsx"));

const TurnData = createContext(null);

function DataTable({ node, onOpen }) {
  const { rows, fields, result } = node;
  const withMaterials = rows.some(
    (row) =>
      (row.submission_id ?? row.application_id) && row.links?.submission_url,
  );
  return (
    <div
      className="answer-table"
      tabIndex={0}
      role="region"
      aria-label="查询明细"
    >
      <table aria-label="查询明细">
        <thead>
          <tr>
            {fields.map((key) => (
              <th key={key} scope="col">
                {key === "application_status"
                  ? "申请状态"
                  : labelFor(key, result.applied_query?.domain)}
              </th>
            ))}
            {withMaterials && <th scope="col">材料</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              {fields.map((key) => (
                <td key={key}>{formatValue(row[key])}</td>
              ))}
              {withMaterials && (
                <td>
                  <SafeLink
                    type="submission"
                    url={row.links?.submission_url}
                    expectedId={row.submission_id ?? row.application_id}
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

function ResultView({ node }) {
  const { onDrilldown, onOpen } = useContext(TurnData);
  const { result, component, card } = node;
  const drill = (patch, label) =>
    onDrilldown(result.query_run_id, patch, label);
  switch (component) {
    case "Metric":
      return (
        <div className="bound-metric">
          <span>{card.label}</span>
          <strong>{card.value}</strong> {card.unit}
        </div>
      );
    case "Drilldown":
      return (
        <button
          type="button"
          className="agent-link"
          onClick={() => drill(card.drilldown_patch, card.label)}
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
    case "Evidence":
      return (
        <Evidence
          sources={result.sources}
          notice={result.summary?.notice}
          onOpen={onOpen}
        />
      );
    case "DataTable":
      return <DataTable node={node} onOpen={onOpen} />;
    default:
      return <ResultChart node={node} drill={drill} />;
  }
}

function View({ props, buildChild }) {
  const { nodes, onAsk, submit } = useContext(TurnData);
  const node = nodes[props.index];
  const { component, text, result } = node;
  const children = props.children?.map((id) => (
    <React.Fragment key={id}>{buildChild(id)}</React.Fragment>
  ));
  if (component === "Accordion")
    return (
      <details data-component={component}>
        <summary>{text || "展开详情"}</summary>
        {children}
      </details>
    );
  return (
    <div data-component={component} data-run={node.run}>
      {component === "Followup" ? (
        <button
          type="button"
          className="agent-link"
          onClick={() => submit(text)}
        >
          {text}
        </button>
      ) : component === "Text" ? (
        <p>{text}</p>
      ) : (
        text && <h3>{text}</h3>
      )}
      {children}
      {result && (
        <>
          <ResultView node={node} />
          <button
            type="button"
            className="ask-run"
            onClick={() => onAsk(result, node)}
          >
            引用追问
          </button>
        </>
      )}
    </div>
  );
}

const names = [
  ...layouts,
  ...literals,
  ...Object.keys(chartTypes),
  ...resultViews,
  "Metric",
  "DataTable",
];
const catalog = new Catalog(
  "https://innograd.local/teacher/catalog.json",
  "v0.9",
  names.map((name) =>
    createComponentImplementation(
      {
        name,
        schema: z.object({
          index: z.number(),
          children: z.array(z.string()).optional(),
        }),
      },
      View,
    ),
  ),
  [],
);

function compile(roots) {
  const processor = new MessageProcessor([catalog]);
  const nodes = [];
  roots.forEach((root, i) => {
    const surfaceId = `view-${i}`;
    const components = [];
    function visit(node) {
      const index = nodes.push(node) - 1;
      const id = node === root ? "root" : `node-${index}`;
      const component = { id, component: node.component, index };
      components.push(component);
      if (node.children) component.children = node.children.map(visit);
      return id;
    }
    visit(root);
    processor.processMessages([
      { version: "v0.9", createSurface: { surfaceId, catalogId: catalog.id } },
      { version: "v0.9", updateComponents: { surfaceId, components } },
    ]);
  });
  return { nodes, surfaces: Array.from(processor.model.surfacesMap.values()) };
}

export default function TeacherVisual({ roots, ...actions }) {
  const { nodes, surfaces } = useMemo(() => compile(roots), [roots]);
  return (
    <section className="teacher-visual" aria-label="查询结果可视化">
      <TurnData.Provider value={{ nodes, ...actions }}>
        {surfaces.map((surface) => (
          <div
            className="teacher-view"
            data-surface={surface.id}
            key={surface.id}
          >
            <A2uiSurface surface={surface} />
          </div>
        ))}
      </TurnData.Provider>
    </section>
  );
}
