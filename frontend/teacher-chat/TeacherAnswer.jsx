import React, { useMemo } from "react";
import { assistantText, labelFor } from "./field-labels.js";
import { bindAnswer, metricAction } from "./answer.js";
import {
  CountLink,
  materialNames,
  RecordLink,
  runAnchor,
  titleFromQuery,
} from "./ResultBlocks.jsx";

const NativeAnswer = React.lazy(() => import("./NativeAnswer.jsx"));
const TeacherVisual = React.lazy(() => import("./TeacherVisual.jsx"));

class SurfaceBoundary extends React.Component {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    if (this.state.failed)
      return (
        <p role="status" className="answer-error">
          图表未能显示，请重新提问。
        </p>
      );
    return (
      <React.Suspense fallback={<p role="status">正在加载查询视图…</p>}>
        {this.props.children}
      </React.Suspense>
    );
  }
}

function focusSource(event, id) {
  event.preventDefault();
  const card = event.currentTarget
    .closest(".teacher-turn")
    .querySelector(`#${id}`);
  const source = card?.closest(".visual-evidence-toggle");
  if (!source) return;
  for (
    let section = source;
    section;
    section = section.parentElement.closest("details")
  ) {
    section.open = true;
  }
  card.focus({ preventScroll: true });
  card.scrollIntoView({ block: "start" });
}

function Citation({ run, runIds, children }) {
  const id = runAnchor(runIds[Number(run.slice(1)) - 1]);
  if (!id) return children ?? null;
  return (
    <a
      className={children ? "record-link" : "analysis-citation"}
      href={`#${id}`}
      aria-label={children ? undefined : `查看来源 ${run.slice(1)}`}
      onClick={(event) => focusSource(event, id)}
    >
      {children ?? `[${run.slice(1)}]`}
    </a>
  );
}

function sourceTitle(result) {
  const query = result.applied_query;
  if (result.portrait) return result.portrait.student_name + "的成长画像";
  const domain = labelFor(query?.domain) || "归档材料";
  const dimensions = query?.group_by
    ?.map((key) => labelFor(key, query.domain))
    .join("、");
  const subject = dimensions
    ? dimensions + "统计"
    : result.items?.length
      ? "明细"
      : "汇总";
  return [titleFromQuery(query, ""), domain + subject]
    .filter(Boolean)
    .join(" · ");
}

export function Sources({ sources, renderResult, expanded = false }) {
  if (!sources.length) return null;
  const links = sources.map(({ result, run }) => (
    <details
      key={result.query_run_id}
      className="visual-evidence-toggle"
      open={expanded}
    >
      <summary>
        <span>[{run.slice(1)}]</span>
        {sourceTitle(result)}
      </summary>
      {renderResult(result, run.slice(1))}
    </details>
  ));
  return (
    <div className="answer-sources">
      <span>回答来源</span>
      <div>
        {links.slice(0, 3)}
        {links.length > 3 && (
          <details className="more-sources">
            <summary>展开更多</summary>
            {links.slice(3)}
          </details>
        )}
      </div>
    </div>
  );
}

export function LinkedText({ text, sources, runIds, onOpen }) {
  const matches = new Map();
  function add(item, field, run, name = item[field]) {
    const id =
      field === "student_name"
        ? item.student_id
        : (item.submission_id ?? item.application_id);
    if (!id || typeof name !== "string" || !name || !text.includes(name))
      return;
    const prior = matches.get(name);
    if (prior && (prior.id !== id || prior.field !== field)) {
      matches.set(name, { run: prior.run === run ? run : null });
    } else if (!prior) {
      matches.set(name, { item, field, id, run });
    }
  }
  for (const { result, run } of sources) {
    for (const item of result.items ?? []) {
      add(item, "student_name", run);
      for (const field of materialNames)
        add(item, field, run, item[field] ?? item.fields?.[field]);
      for (const application of item.applications ?? []) {
        add(application, "title", run);
        add(application, "task_title", run);
      }
    }
    for (const source of result.sources ?? []) {
      for (const pointer of source.field_pointers ?? []) {
        if (materialNames.has(pointer.field))
          add(source, pointer.field, run, pointer.value);
      }
    }
    if (result.portrait) {
      add(result.portrait, "student_name", run);
      for (const item of result.portrait.records ?? []) add(item, "title", run);
    }
  }
  if (!matches.size) return assistantText(text);
  const names = [...matches.keys()].sort((a, b) => b.length - a.length);
  const pattern = new RegExp(
    `(${names.map((name) => name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`,
    "g",
  );
  return text.split(pattern).map((part, i) => {
    const match = matches.get(part);
    if (!match) return assistantText(part);
    if (!match.item)
      return runIds && match.run ? (
        <Citation key={i} run={match.run} runIds={runIds}>
          {part}
        </Citation>
      ) : (
        part
      );
    return (
      <RecordLink key={i} item={match.item} field={match.field} onOpen={onOpen}>
        {part}
      </RecordLink>
    );
  });
}

function factValue({ card, other, operation }) {
  if (!other) return card.value;
  if (operation === "difference") return card.value - other.value;
  return (card.value / other.value).toLocaleString("zh-CN", {
    style: "percent",
    maximumSignificantDigits: 5,
  });
}

function Fact({ block, inline, runIds, onDrilldown }) {
  const { card, other, operation, run } = block;
  const value = factValue(block);
  const unit = operation === "ratio" ? "" : card.unit;
  const label =
    card.label + (other ? (operation === "ratio" ? "比值" : "差值") : "");
  const number = other ? (
    value
  ) : (
    <CountLink
      action={block.group_key ? card.action : metricAction(card)}
      people={card.unit === "人"}
      label={`${label} ${value}${unit}`}
      drill={(action) => onDrilldown(runIds[Number(run.slice(1)) - 1], action)}
    >
      {value}
    </CountLink>
  );
  if (inline)
    return (
      <strong
        data-block="Fact"
        data-run={run}
        title={`${label} ${value} ${unit}`.trim()}
        aria-label={`${label} ${value} ${unit}`.trim()}
      >
        {number}
      </strong>
    );
  return (
    <span data-run={run}>
      {card.label}{" "}
      {other && (
        <>
          {card.value} {card.unit}
          {operation === "difference" ? " − " : " ÷ "}
          {other.value} {other.unit} ={" "}
        </>
      )}
      <strong>{number}</strong> {unit}
    </span>
  );
}

function Paragraph({ blocks, sources, runIds, onOpen, onDrilldown }) {
  if (!blocks.length) return null;
  const { run } = blocks[0];
  const type = blocks.length > 1 ? "Text" : blocks[0].type;
  const refs = [
    ...new Set(
      blocks.flatMap((b) => b.runs ?? [b.run, b.compare_run].filter(Boolean)),
    ),
  ];
  const cited = refs.length
    ? sources.filter((s) => refs.includes(s.run))
    : sources;
  return (
    <div
      data-block={type}
      data-run={run}
      data-runs={refs.join(" ") || undefined}
      aria-label={type === "Inference" ? "推断" : undefined}
    >
      <p>
        {blocks.map((block, i) =>
          block.type === "Fact" ? (
            <Fact
              key={i}
              block={block}
              inline={type === "Text"}
              runIds={runIds}
              onDrilldown={onDrilldown}
            />
          ) : (
            <LinkedText
              key={i}
              text={block.text}
              sources={
                block.runs?.length
                  ? cited.filter((s) => block.runs.includes(s.run))
                  : cited
              }
              runIds={runIds}
              onOpen={onOpen}
            />
          ),
        )}
      </p>
      {refs.map((ref) => (
        <Citation key={ref} run={ref} runIds={runIds} />
      ))}
    </div>
  );
}

function bindRegion(raw, runIds, results) {
  const answer = raw
    ? bindAnswer(raw, runIds, results)
    : { blocks: [], evidenceRuns: new Set() };
  const sources = runIds.flatMap((id, index) => {
    const result = results.find((item) => item.query_run_id === id);
    return result && runAnchor(id) ? [{ result, run: `r${index + 1}` }] : [];
  });
  return { answer, sources, runIds };
}

function bindUpdate(update) {
  if (!update) return null;
  return {
    ...bindRegion(update.answer, [update.result.query_run_id], [update.result]),
    messages: update.messages,
  };
}

export default function TeacherAnswer(props) {
  if (props.messages?.[0]?.version === "1.0") {
    const { messages, runIds, results, api, onOpen, streaming } = props;
    return (
      <SurfaceBoundary>
        <NativeAnswer
          messages={messages}
          runIds={runIds}
          results={results}
          api={api}
          onOpen={onOpen}
          streaming={streaming}
        />
      </SurfaceBoundary>
    );
  }
  return <LegacyAnswer {...props} />;
}

function LegacyAnswer({
  raw,
  runIds,
  results,
  renderResult,
  messages,
  view,
  streaming = false,
  ...actions
}) {
  const regions = useMemo(() => {
    try {
      return {
        main: bindUpdate(view?.main) ?? bindRegion(raw, runIds, results),
        detail: bindUpdate(view?.detail),
      };
    } catch {
      return null;
    }
  }, [raw, runIds, results, view]);
  if (!regions || !messages?.length)
    return streaming ? null : (
      <>
        <p className="answer-error" role="status">
          回答与当前数据不匹配，请重新提问。
        </p>
        <Sources
          sources={results.map((result, index) => ({
            result,
            run: `r${index + 1}`,
          }))}
          renderResult={renderResult}
        />
      </>
    );
  const references = Object.values(regions).flatMap((region) =>
    region && region.answer.blocks.length
      ? region.sources.filter(
          (source) => !region.answer.evidenceRuns.has(source.run),
        )
      : [],
  );
  return (
    <>
      <SurfaceBoundary>
        <div className="teacher-answer" data-kind={regions.main.answer.kind}>
          <TeacherVisual
            streaming={streaming}
            messages={messages}
            regions={regions}
            renderParagraph={(region, start, end) => (
              <Paragraph
                blocks={region.answer.blocks.slice(start, end)}
                sources={region.sources}
                runIds={region.runIds}
                onOpen={actions.onOpen}
                onDrilldown={actions.onDrilldown}
              />
            )}
            renderEvidence={(region, run) => (
              <Sources
                sources={region.sources.filter((source) => source.run === run)}
                renderResult={renderResult}
                expanded
              />
            )}
            {...actions}
          />
        </div>
      </SurfaceBoundary>
      {!streaming && (
        <Sources
          sources={references.map((source, index) => ({
            ...source,
            run: `r${index + 1}`,
          }))}
          renderResult={renderResult}
        />
      )}
    </>
  );
}
