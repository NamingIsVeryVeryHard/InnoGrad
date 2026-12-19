import { drillResult } from "./query.ts";
import React, {
  createContext,
  useContext,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { A2uiSurface, createComponentImplementation } from "@a2ui/react";
import { Catalog, MessageProcessor } from "@a2ui/web_core";
import { DynamicNumberSchema } from "@a2ui/web_core/v1_0";
import definition from "../../backend/app/teacher_agent/catalog.json";
import { renderMarkdown } from "../chat-markdown.js";
import { chartTypes, layouts, metricAction, tableRows } from "./answer.js";
import { LinkedText } from "./TeacherAnswer.jsx";
import { assistantText } from "./field-labels.js";
import {
  FilterChips,
  Pagination,
  PaperTable,
  Portrait,
  RecordLink,
  submissionLabels,
  SafeLink,
  materialNames,
} from "./ResultBlocks.jsx";
import { rendererFunctions } from "./local-controls.js";
import { ResultView, Tabs } from "./ResultViews.jsx";

const Answer = createContext(null);

function InlineResult({ result, onOpen, drill }) {
  return (
    <div className="answer-detail" data-run-id={result.query_run_id}>
      {result.items?.length > 0 && result.summary?.headline && (
        <p>{result.summary.headline}</p>
      )}
      <FilterChips
        query={result.applied_query}
        items={result.items}
        names={
          new Map(
            result.items.map((item) => [item.student_id, item.student_name]),
          )
        }
        onDrilldown={(action) => drill(result.query_run_id, action)}
      />
      {result.portrait ? (
        <Portrait
          portrait={result.portrait}
          sources={result.sources ?? []}
          onOpen={onOpen}
        />
      ) : result.items?.length ? (
        <PaperTable
          items={result.items}
          domain={result.applied_query?.domain}
          onOpen={onOpen}
        />
      ) : (
        <p>{result.summary?.headline || "没有符合条件的记录。"}</p>
      )}
      <Pagination result={result} onDrilldown={drill} />
    </div>
  );
}

function InteractiveResult({ node, context }) {
  const { api, onOpen } = useContext(Answer);
  const [detail, setDetail] = useState(null);
  const request = useRef(null);
  useLayoutEffect(() => () => request.current?.abort(), []);

  async function drill(runId, action) {
    if (!api) return;
    request.current?.abort();
    const key = JSON.stringify([runId, action]);
    if (detail?.key === key) {
      setDetail(null);
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    const isRoot = node.result
      ? runId === node.result.query_run_id
      : node.rows?.some((row) => row.runId === runId);
    const origin = isRoot ? key : (detail?.key ?? key);
    setDetail({ key: origin, notice: "正在更新…" });
    try {
      const { result } = await drillResult(
        api,
        runId,
        action,
        "inline",
        controller.signal,
      );
      if (!controller.signal.aborted) setDetail({ key: origin, result });
    } catch (error) {
      if (controller.signal.aborted) return;
      setDetail({
        key: origin,
        notice: [403, 404].includes(error.status)
          ? "查询范围已变更，请重新查询。"
          : "暂时无法更新，请重试。",
      });
    }
  }

  const content = detail?.notice ? (
    <p role="status">{detail.notice}</p>
  ) : detail?.result ? (
    <InlineResult result={detail.result} onOpen={onOpen} drill={drill} />
  ) : null;
  function detailFor(action, runId = node.result?.query_run_id) {
    return detail?.key === JSON.stringify([runId, action]) ? content : null;
  }

  if (node.component === "Filters" && detail?.result) {
    return (
      <div data-component="Filters" data-run={node.run}>
        <button
          type="button"
          className="agent-link"
          onClick={() => setDetail(null)}
        >
          恢复原筛选
        </button>
        {content}
      </div>
    );
  }

  return (
    <div data-component={node.component} data-run={node.run}>
      <ResultView
        context={context}
        node={node}
        onOpen={onOpen}
        onDrilldown={drill}
        detailFor={detailFor}
      />
      {node.component !== "BarChart" &&
        node.component !== "CompareBars" &&
        content}
    </div>
  );
}

function StudentHeader({ props }) {
  const { runs, onOpen } = useContext(Answer);
  const student = runs.get(props.run)?.portrait;
  if (!student) return null;
  const description = [
    student.year,
    student.degree,
    student.major,
    student.direction,
  ]
    .filter((value) => value && value !== "待补录" && value !== "未标注")
    .join(" · ");
  return (
    <div className="student-header">
      <span aria-hidden="true">{student.student_name.slice(0, 1)}</span>
      <div>
        <RecordLink item={student} field="student_name" onOpen={onOpen}>
          {student.student_name}
        </RecordLink>
        <small>{student.student_number}</small>
        {description && <div>{description}</div>}
      </div>
    </div>
  );
}

function Result({ component, props, context }) {
  const { runs, streaming } = useContext(Answer);
  if (component === "CompareBars") {
    if (!Array.isArray(props.runs) || !props.metric) return null;
    const rows = [];
    for (let index = 0; index < props.runs.length; index++) {
      const run = props.runs[index];
      const runResult = runs.get(run);
      const card = runResult?.summary?.metrics?.find(
        (entry) => entry.key === props.metric && entry.group_key == null,
      );
      if (!card || card.value == null) continue;
      const label = props.labels?.[index]?.trim();
      rows.push({
        key: `${run}-${index}`,
        runId: runResult.query_run_id,
        label:
          label && label !== run ? assistantText(label) : `第 ${index + 1} 组`,
        value: card.value,
        unit: card.unit,
        card,
        action: metricAction(card),
      });
    }
    if (!rows.length) return null;
    const unit = rows[0].unit;
    if (rows.some((row) => row.unit !== unit)) return null;
    return (
      <InteractiveResult
        node={{
          ...props,
          component,
          title: rows[0].card.label,
          unit,
          rows,
        }}
        context={context}
      />
    );
  }
  const result = runs.get(props.run);
  if (!result) return null;
  const node = { ...props, component, result };
  if (component === "Metric") {
    const metric = result.summary.metrics.find(
      (card) => card.key === props.metric && card.group_key == null,
    );
    if (!metric || props.value == null) return null;
    node.card = { ...metric, value: props.value };
  } else if (component === "DataTable" || component === "RecordSearch") {
    const table =
      component === "RecordSearch"
        ? { items: result.items, summary: {} }
        : result;
    if (!table.items?.length && !table.summary.breakdown?.length)
      return streaming ? null : <p>没有符合条件的记录。</p>;
    node.rows = tableRows(table, props.fields);
    node.filters ??= [];
  } else if (Object.hasOwn(chartTypes, component)) {
    if (!result.summary.breakdown?.length) return null;
    node.measure ??= "record_count";
  } else if (component === "Portrait" && !result.portrait) return null;
  return <InteractiveResult node={node} context={context} />;
}

function Layout({ component, props, buildChild, context }) {
  const { children: ids } = props;
  const text = assistantText(props.text);
  const children = ids.map((id) => (
    <React.Fragment key={id}>{buildChild(id)}</React.Fragment>
  ));
  if (component === "Tabs") {
    const labels = context.componentModel.properties.children.map(
      (id) => context.surfaceComponents.get(id)?.properties ?? {},
    );
    return (
      <Tabs context={context} node={{ text, children: labels }}>
        {children}
      </Tabs>
    );
  }
  if (component === "Accordion")
    return (
      <details data-component={component}>
        <summary>{text || "展开详情"}</summary>
        {children}
      </details>
    );
  return (
    <div data-component={component}>
      {text && <h3>{text}</h3>}
      {children}
    </div>
  );
}

const VOID_TAGS = new Set(["br", "hr"]);
const CODE_TAGS = new Set(["code", "pre"]);
const HEADING_INLINE_TAGS = new Set(["strong", "em", "del", "code", "br"]);
const TRIM_WHITESPACE_PARENTS = new Set([
  "table",
  "thead",
  "tbody",
  "tr",
  "ul",
  "ol",
]);
const MARKDOWN_ATTRS = {
  colspan: "colSpan",
  rowspan: "rowSpan",
  start: "start",
  title: "title",
};
const CITATION_RUN =
  /(\[r\d+:\d+\](?:[ \t]*\[r\d+:\d+\])*)([，。；：、！？）》”’.,;:!?)]+)?/g;

function renderProseLeaf(text, { sources, onOpen, references }, keyPrefix) {
  if (!text) return null;
  const nodes = [];
  let cursor = 0;
  let index = 0;
  for (const match of text.matchAll(CITATION_RUN)) {
    const start = match.index;
    if (start > cursor) {
      nodes.push(
        <LinkedText
          key={`${keyPrefix}-t-${index++}`}
          text={text.slice(cursor, start)}
          sources={sources}
          onOpen={onOpen}
        />,
      );
    }
    const tokens = match[1].match(/\[r\d+:\d+\]/g) ?? [];
    const records = tokens
      .map((token) => references.get(token))
      .filter(Boolean);
    const trailing = match[2] ?? "";
    if (records.length) {
      nodes.push(
        <React.Fragment key={`${keyPrefix}-c-${index++}`}>
          {"\u2060"}
          <span className="citation-group">
            {records.map((record, itemIndex) => (
              <SafeLink
                key={itemIndex}
                type="submission"
                expectedId={record.source.submission_id}
                versionId={record.source.version_id}
                url={record.source.submission_url}
                onOpen={onOpen}
                className="analysis-citation"
              >
                <span title={record.title}>[{record.number}]</span>
              </SafeLink>
            ))}
            {trailing}
          </span>
        </React.Fragment>,
      );
    } else if (trailing) {
      nodes.push(trailing);
    }
    cursor = start + match[0].length;
  }
  if (cursor < text.length) {
    nodes.push(
      <LinkedText
        key={`${keyPrefix}-t-${index++}`}
        text={text.slice(cursor)}
        sources={sources}
        onOpen={onOpen}
      />,
    );
  }
  return nodes;
}

function elementProps(node, key) {
  const props = { key };
  for (const attr of node.attributes) {
    const reactName = MARKDOWN_ATTRS[attr.name];
    if (reactName) props[reactName] = attr.value;
  }
  return props;
}

function fragmentToReact(
  nodes,
  ctx,
  { inCode = false, inlineOnly = false, trimWhitespace = false } = {},
  keyPrefix = "m",
) {
  const output = [];
  let blockCount = 0;
  Array.from(nodes).forEach((node, index) => {
    const key = `${keyPrefix}-${index}`;
    if (node.nodeType === 3) {
      const value = node.nodeValue ?? "";
      if (trimWhitespace && !value.trim()) return;
      if (inCode) {
        output.push(assistantText(value));
      } else {
        const rendered = renderProseLeaf(value, ctx, key);
        if (rendered) output.push(...rendered);
      }
      return;
    }
    if (node.nodeType !== 1) return;
    const tag = node.tagName.toLowerCase();
    const nextInCode = inCode || CODE_TAGS.has(tag);
    if (inlineOnly && !HEADING_INLINE_TAGS.has(tag)) {
      if (VOID_TAGS.has(tag)) return;
      const unwrapped = fragmentToReact(
        node.childNodes,
        ctx,
        { inCode: nextInCode, inlineOnly: true },
        key,
      );
      if (unwrapped.length) {
        if (blockCount > 0) output.push(<br key={`${key}-br`} />);
        output.push(...unwrapped);
        blockCount += 1;
      }
      return;
    }
    const props = elementProps(node, key);
    if (VOID_TAGS.has(tag)) {
      output.push(React.createElement(tag, props));
      return;
    }
    const children = fragmentToReact(
      node.childNodes,
      ctx,
      {
        inCode: nextInCode,
        inlineOnly,
        trimWhitespace: TRIM_WHITESPACE_PARENTS.has(tag),
      },
      key,
    );
    output.push(React.createElement(tag, props, ...children));
  });
  return output;
}

function Literal({ component, props }) {
  const { sources, onOpen, references } = useContext(Answer);
  const text = props.text ?? "";
  const fragment = useMemo(
    () => renderMarkdown(text, { controlled: true }),
    [text],
  );
  const ctx = { sources, onOpen, references };
  if (component === "Heading") {
    return (
      <div data-component={component}>
        <h3>
          {fragmentToReact(fragment.childNodes, ctx, {
            inlineOnly: true,
            trimWhitespace: true,
          })}
        </h3>
      </div>
    );
  }
  return (
    <div data-component={component}>
      {fragmentToReact(fragment.childNodes, ctx, { trimWhitespace: true })}
    </div>
  );
}

function Materials({ records }) {
  const { onOpen } = useContext(Answer);
  if (!records?.length) return null;
  const links = (
    <div className="material-citations" aria-label="材料来源">
      {records.map(({ source, title, number }) => (
        <SafeLink
          key={source.version_id ?? source.submission_id}
          type="submission"
          expectedId={source.submission_id}
          versionId={source.version_id}
          url={source.submission_url}
          onOpen={onOpen}
          className="record-link"
        >
          <span title={title}>
            [{number}] {title}
          </span>
        </SafeLink>
      ))}
    </div>
  );
  if (records.length < 3) return links;
  return (
    <details className="material-disclosure">
      <summary>材料来源（{records.length}）</summary>
      {links}
    </details>
  );
}

function Evidence({ context }) {
  const { citations } = useContext(Answer);
  return (
    <Materials
      records={citations.get(
        context.surfaceComponents.get(context.componentModel.id),
      )}
    />
  );
}

function materialCitations(surfaces, sources) {
  const targets = new Map();
  for (const surface of surfaces) {
    for (const model of surface.componentsModel.values) {
      if (model.type === "Evidence" && !targets.has(model.properties.run))
        targets.set(model.properties.run, model);
    }
  }
  const seen = new Map();
  const references = new Map();
  const citations = new Map();
  for (const { run, result } of sources) {
    const target = targets.get(run);
    const items = new Map(
      result.items?.flatMap((item) =>
        (item.applications ?? [item]).map((record) => [
          record.submission_id ?? record.application_id,
          record,
        ]),
      ),
    );
    for (const [index, source] of (result.sources ?? []).entries()) {
      const id = source.submission_id;
      if (!id) continue;
      const key = JSON.stringify([id, source.version_id]);
      if (!seen.has(key)) {
        const item = items.get(id);
        const title =
          source.field_pointers?.find((p) => materialNames.has(p.field))
            ?.value ||
          Array.from(
            materialNames,
            (key) => item?.[key] || item?.fields?.[key],
          ).find(Boolean) ||
          "材料详情";
        const record = { source, title, number: seen.size + 1 };
        seen.set(key, record);
        if (!citations.has(target)) citations.set(target, []);
        citations.get(target).push(record);
      }
      references.set(`[${run}:${index + 1}]`, seen.get(key));
    }
  }
  const labels = submissionLabels(
    Array.from(seen.values(), ({ source, title }) => ({
      submission_id: source.submission_id,
      title,
    })),
  );
  for (const record of seen.values()) {
    const label = labels.get(record.source.submission_id);
    if (label) record.title += " · " + label;
  }
  return { citations, references };
}

const api = Catalog.fromJson(definition);
const views = new Map([
  ...layouts.map((name) => [name, Layout]),
  ["Text", Literal],
  ["Heading", Literal],
  ["StudentHeader", StudentHeader],
  ["Evidence", Evidence],
]);
const catalog = new Catalog(
  api.id,
  api.protocolVersion,
  Array.from(api.components.values(), ({ name, schema }) => {
    const View = views.get(name) ?? Result;
    // Only the server can attach the verified metric path after Express parsing.
    if (name === "Metric")
      schema = schema.extend({ value: DynamicNumberSchema });
    return createComponentImplementation({ name, schema }, (args) => (
      <View {...args} component={name} />
    ));
  }),
  rendererFunctions,
);

export default function NativeAnswer({
  messages,
  runIds,
  results,
  ...actions
}) {
  const current = useRef(null);
  const [surfaces, setSurfaces] = useState([]);
  useLayoutEffect(() => {
    const processor = new MessageProcessor([catalog]);
    current.current = { processor, applied: [] };
    return () => processor.dispose();
  }, []);
  useLayoutEffect(() => {
    const state = current.current;
    const signatures = messages.map((message) => JSON.stringify(message));
    const changed = signatures.findIndex(
      (value, index) => value !== state.applied[index],
    );
    const delta = [];
    const ids = new Set(
      messages.flatMap(({ createSurface }) =>
        createSurface ? [createSurface.surfaceId] : [],
      ),
    );
    for (const surfaceId of state.processor.getSurfaces().keys()) {
      if (!ids.has(surfaceId))
        delta.push({ version: "1.0", deleteSurface: { surfaceId } });
    }
    if (changed >= 0) {
      for (const message of messages.slice(changed)) {
        const create = message.createSurface;
        if (!create || !state.processor.getSurface(create.surfaceId)) {
          delta.push(message);
        } else if (create.components?.length) {
          // The stream extends prose by replacing its createSurface snapshot.
          delta.push({
            version: "1.0",
            updateComponents: {
              surfaceId: create.surfaceId,
              components: create.components,
            },
          });
        }
      }
    }
    if (delta.length) state.processor.processMessages(delta);
    state.applied = signatures;
    setSurfaces(
      Array.from(ids, (id) => state.processor.getSurface(id)).filter(
        (surface) => surface?.componentsModel.has(surface.rootId),
      ),
    );
  }, [messages]);

  const runs = new Map();
  runIds.forEach((id, index) => {
    const result = results.find((item) => item.query_run_id === id);
    if (result) runs.set("r" + (index + 1), result);
  });
  const sources = Array.from(runs, ([run, result]) => ({ run, result }));
  const { citations, references } = materialCitations(surfaces, sources);
  const latest = sources.findLast(({ result }) => result.applied_query);
  const hasFilters = surfaces.some((surface) =>
    Array.from(surface.componentsModel.values).some(
      (component) => component.type === "Filters",
    ),
  );
  return (
    <Answer.Provider
      value={{ ...actions, runs, sources, citations, references }}
    >
      <div className="teacher-answer">
        {!actions.streaming && latest && !hasFilters && (
          <InteractiveResult
            key={latest.result.query_run_id}
            node={{ ...latest, component: "Filters" }}
          />
        )}
        {surfaces.map((surface) => (
          <div
            className="teacher-view"
            key={surface.id}
            data-surface={surface.id}
          >
            <A2uiSurface surface={surface} />
          </div>
        ))}
        <Materials records={citations.get(undefined)} />
      </div>
    </Answer.Provider>
  );
}
