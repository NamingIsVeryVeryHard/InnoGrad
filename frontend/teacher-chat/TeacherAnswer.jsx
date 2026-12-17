import React, { useMemo } from "react";
import { bindAnswer } from "./answer.js";
import { runAnchor } from "./ResultBlocks.jsx";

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
          无法显示图表，请展开查询结果。
        </p>
      );
    return (
      <React.Suspense fallback={<p role="status">正在加载查询视图…</p>}>
        {this.props.children}
      </React.Suspense>
    );
  }
}

function Citation({ run, runIds }) {
  const id = runAnchor(runIds[Number(run.slice(1)) - 1]);
  if (!id) return null;
  function focusSource(event) {
    event.preventDefault();
    const card = event.currentTarget
      .closest(".teacher-turn")
      .querySelector(`#${id}`);
    if (!card) return;
    card.closest("details").open = true;
    card.focus({ preventScroll: true });
    card.scrollIntoView({ block: "start" });
  }
  return (
    <a className="analysis-citation" href={`#${id}`} onClick={focusSource}>
      依据 {run.slice(1)}
    </a>
  );
}

function factValue({ card, other, operation }) {
  if (!other) return card.value;
  if (operation === "difference") return card.value - other.value;
  return (card.value / other.value).toLocaleString("zh-CN", {
    style: "percent",
    maximumSignificantDigits: 5,
  });
}

function Fact({ block, inline }) {
  const { card, other, operation, run } = block;
  const value = factValue(block);
  const unit = operation === "ratio" ? "" : card.unit;
  const label =
    card.label + (other ? (operation === "ratio" ? "比值" : "差值") : "");
  if (inline)
    return (
      <strong
        data-block="Fact"
        data-run={run}
        title={`${label} ${value} ${unit}`.trim()}
        aria-label={`${label} ${value} ${unit}`.trim()}
      >
        {value}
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
      <strong>{value}</strong> {unit}
    </span>
  );
}

function paragraphs(blocks) {
  const groups = [];
  for (let i = 0; i < blocks.length; i++) {
    const group = [blocks[i]];
    if (i === 0 && blocks[i].type === "Fact" && blocks[i + 1]?.type === "Text") {
      group.push(blocks[++i]);
    }
    if (blocks[i].type === "Text") {
      while (blocks[i + 1]?.type === "Fact" && blocks[i + 2]?.type === "Text") {
        group.push(blocks[++i], blocks[++i]);
      }
    }
    groups.push(group);
  }
  return groups;
}

function Paragraph({ blocks, runIds }) {
  const { run } = blocks[0];
  const type = blocks.length > 1 ? "Text" : blocks[0].type;
  const references = new Set(
    blocks.flatMap((b) => b.runs ?? [b.run, b.compare_run].filter(Boolean)),
  );
  return (
    <div data-block={type} data-run={run}>
      {type === "Inference" && <small>推断</small>}
      <p>
        {blocks.map((block, i) =>
          block.type === "Fact" ? (
            <Fact key={i} block={block} inline={type === "Text"} />
          ) : (
            block.text
          ),
        )}
        {[...references].map((ref) => (
          <Citation key={ref} run={ref} runIds={runIds} />
        ))}
      </p>
    </div>
  );
}

export default function TeacherAnswer({
  raw,
  runIds,
  results,
  children,
  ...actions
}) {
  const answer = useMemo(() => {
    try {
      return bindAnswer(raw, runIds, results);
    } catch {
      return null;
    }
  }, [raw, runIds, results]);
  if (!answer)
    return (
      <>
        <p className="answer-error" role="status">
          回答与当前数据不匹配，请重新提问。
        </p>
        {children}
      </>
    );
  return (
    <div className="teacher-answer" data-kind={answer.kind}>
      {answer.kind !== "answer" && (
        <strong>
          {answer.kind === "clarification" ? "需要补充信息" : "暂不支持"}
        </strong>
      )}
      {answer.kind === "answer" &&
        answer.blocks.some((block) => block.type === "Text") && (
          <small>
            {answer.blocks.some((block) => block.type === "Fact")
              ? "助手解读 · 加粗数值来自查询"
              : "助手解读"}
          </small>
        )}
      {paragraphs(answer.blocks).map((blocks, index) => (
        <Paragraph key={index} blocks={blocks} runIds={runIds} />
      ))}
      {answer.surfaces.length > 0 && (
        <SurfaceBoundary>
          <TeacherVisual roots={answer.surfaces} {...actions} />
        </SurfaceBoundary>
      )}
      {results.length > 0 && (
        <details className="visual-evidence-toggle">
          <summary>查看完整结果与来源（{results.length}）</summary>
          {children}
        </details>
      )}
    </div>
  );
}
