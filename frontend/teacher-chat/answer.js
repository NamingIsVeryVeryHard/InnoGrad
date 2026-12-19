import { z } from "zod";
import { groupValue } from "./field-labels.js";

const run = z.string().regex(/^r[1-9]\d{0,8}$/);
const field = z
  .string()
  .regex(/^[a-z][a-z0-9_]*$/)
  .max(100);
const text = z.string().min(1).max(4000);
const block = z.discriminatedUnion("type", [
  z.strictObject({ type: z.literal("UI"), node: z.unknown() }),
  z.strictObject({
    type: z.enum(["Text", "Inference"]),
    text,
    runs: z.array(run).max(16).default([]),
  }),
  z.strictObject({
    type: z.literal("Fact"),
    run,
    metric: field,
    group_key: z.record(field, z.string().nullable()).nullish(),
    compare_run: run.nullish(),
    operation: z.enum(["difference", "ratio"]).nullish(),
  }),
]);
const answerSchema = z.strictObject({
  kind: z.enum(["answer", "clarification", "unsupported"]).default("answer"),
  blocks: z.array(block).max(64).default([]),
  surfaces: z.array(z.unknown()).max(8).default([]),
});
export const layouts = [
  "Column",
  "Row",
  "Grid",
  "Section",
  "Accordion",
  "Tabs",
];
export const literals = ["Heading", "Text", "Followup"];
export const chartTypes = {
  BarChart: "bar",
  LineChart: "line",
  DonutChart: "doughnut",
};
export const resultViews = [
  "Evidence",
  "Portrait",
  "Drilldown",
  "Filters",
  "Pagination",
];
const nodeSchema = z.discriminatedUnion("component", [
  z.strictObject({
    component: z.enum(layouts),
    text: text.nullish(),
    children: z.array(z.unknown()).min(1).max(64),
  }),
  z.strictObject({ component: z.enum(literals), text }),
  z.strictObject({ component: z.literal("Metric"), run, metric: field }),
  z.strictObject({
    component: z.enum(Object.keys(chartTypes)),
    run,
    measure: z.enum(["record_count", "student_count"]).default("record_count"),
    dimension: field.nullish(),
  }),
  z.strictObject({
    component: z.literal("DataTable"),
    run,
    fields: z.array(field).min(1).max(32),
  }),
  z.strictObject({
    component: z.literal("RecordSearch"),
    run,
    fields: z.array(field).min(1).max(32),
    filters: z.array(field).max(8).default([]),
  }),
  z.strictObject({
    component: z.enum(resultViews),
    run,
    metric: field.nullish(),
  }),
]);

function check(valid) {
  if (!valid) throw new Error("回答与本轮查询结果不匹配");
}

function metricFor(result, key) {
  const matches = result.summary.metrics.filter(
    (m) => m.key === key && m.group_key == null,
  );
  check(matches.length === 1 && Number.isSafeInteger(matches[0].value));
  return matches[0];
}

function visibleColumn(key) {
  return (
    ![
      "id",
      "item_kind",
      "date_field",
      "version_number",
      "simulation",
      "review_actor_type",
    ].includes(key) &&
    !["_id", "_ids", "_key", "_url"].some((suffix) => key.endsWith(suffix))
  );
}

export function groupAction(row, measure) {
  return row.drilldown_patch && row[measure]
    ? { group_key: row.group_key, measure }
    : null;
}

export function metricAction(card) {
  return card.drilldown_patch ? { metric: card.key } : null;
}

export function tableRows({ items, summary }, fields) {
  const groups = summary.breakdown;
  check(new Set(fields).size === fields.length && fields.every(visibleColumn));
  if (
    groups?.length &&
    groups.every((row) =>
      fields.every(
        (key) =>
          ["record_count", "student_count"].includes(key) ||
          Object.hasOwn(row.group_key, key),
      ),
    )
  ) {
    return groups.map((row) => ({
      ...row.group_key,
      group_key: row.group_key,
      groupLabel: Object.keys(row.group_key)
        .map((key) => groupValue(row, key))
        .join(" / "),
      record_count: row.record_count,
      student_count: row.student_count,
      drilldown_patch: row.drilldown_patch,
    }));
  }
  const rows = items?.map((item) =>
    item.item_kind === "achievement_record"
      ? { ...item.fields, ...item }
      : item,
  );
  check(
    rows?.length &&
      rows.every((item) =>
        fields.every(
          (key) =>
            Object.hasOwn(item, key) &&
            (item[key] === null ||
              ["string", "number", "boolean"].includes(typeof item[key])),
        ),
      ),
  );
  return rows;
}

export function bindAnswer(raw, runIds, results) {
  const answer = answerSchema.parse(raw);
  check(answer.blocks.length || answer.surfaces.length);
  check(
    answer.kind === "answer" || answer.blocks.some((b) => b.type === "Text"),
  );
  function resolve(ref) {
    const id = runIds[Number(ref.slice(1)) - 1];
    const result = results.find((item) => item.query_run_id === id);
    check(id && result?.status === "ok");
    return result;
  }
  const evidenceRuns = new Set();
  let remaining = 64;
  let characters = 12000;
  function bindNode(rawNode, depth) {
    check(depth <= 8 && remaining-- > 0);
    const node = nodeSchema.parse(rawNode);
    characters -= node.text?.length ?? 0;
    if (node.children)
      node.children = node.children.map((child) => bindNode(child, depth + 1));
    if (!node.run) return node;
    const result = resolve(node.run);
    node.result = result;
    if (node.metric) node.card = metricFor(result, node.metric);
    if (node.component === "Drilldown") check(node.card?.drilldown_patch);
    if (node.component === "Portrait") check(result.portrait);
    if (node.component === "Evidence") {
      check(result.sources?.length);
      evidenceRuns.add(node.run);
    }
    if (node.component === "RecordSearch") {
      check(node.filters.every((key) => node.fields.includes(key)));
      node.rows = tableRows({ items: result.items, summary: {} }, node.fields);
    }
    if (node.component === "DataTable")
      node.rows = tableRows(result, node.fields);
    if (node.measure) {
      const rows = result.summary.breakdown;
      check(
        rows?.length &&
          rows.every(
            (row) =>
              Number.isSafeInteger(row[node.measure]) &&
              Object.keys(row.group_key).every(visibleColumn),
          ),
      );
      const dimensions = Object.keys(rows[0].group_key).filter((key) =>
        rows.every((row) => Object.hasOwn(row.group_key, key)),
      );
      check(
        node.dimension
          ? dimensions.includes(node.dimension)
          : dimensions.length,
      );
    }
    return node;
  }
  let roots = answer.surfaces.length;
  for (const b of answer.blocks) {
    if (b.type === "UI") {
      check(++roots <= 8);
      b.node = bindNode(b.node, 1);
      continue;
    }
    if (b.type !== "Fact") {
      characters -= b.text.length;
      b.runs.forEach(resolve);
      continue;
    }
    check(Boolean(b.compare_run) === Boolean(b.operation));
    const result = resolve(b.run);
    if (b.group_key) {
      const keys = Object.keys(b.group_key);
      check(keys.length > 0 && keys.length <= 12 && !b.compare_run);
      check(["record_count", "student_count"].includes(b.metric));
      const matches = result.summary.breakdown.filter(
        ({ group_key }) =>
          Object.keys(group_key).length === keys.length &&
          keys.every(
            (key) =>
              Object.hasOwn(group_key, key) &&
              group_key[key] === b.group_key[key],
          ),
      );
      check(matches.length === 1 && Number.isSafeInteger(matches[0][b.metric]));
      const people = b.metric === "student_count";
      const label = keys.map((key) => groupValue(matches[0], key)).join(" / ");
      b.card = {
        label: label + (people ? "人数" : "记录数"),
        value: matches[0][b.metric],
        unit: people
          ? "人"
          : result.applied_query?.domain === "scholarship"
            ? "份"
            : "条",
        action: groupAction(matches[0], b.metric),
      };
      continue;
    }
    b.card = metricFor(result, b.metric);
    if (b.compare_run) {
      b.other = metricFor(resolve(b.compare_run), b.metric);
      check(b.card.unit === b.other.unit && b.card.subject === b.other.subject);
      check(b.operation !== "ratio" || b.other.value !== 0);
    }
  }
  for (const node of answer.surfaces)
    answer.blocks.push({ type: "UI", node: bindNode(node, 1) });
  check(characters >= 0);
  return { ...answer, evidenceRuns };
}
