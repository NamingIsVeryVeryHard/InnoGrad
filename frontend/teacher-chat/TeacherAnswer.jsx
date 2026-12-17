import React, { useMemo } from "react";
import { bindAnswer } from "./answer.js";
import { runAnchor } from "./ResultBlocks.jsx";
import { ToolSteps } from "./TurnRuntime.jsx";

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
    if (blocks[i].type === "UI") {
      while (blocks[i + 1]?.type === "UI") group.push(blocks[++i]);
    }
    if (
      (i === 0 || blocks[i - 1]?.type === "UI") &&
      blocks[i].type === "Fact" &&
      blocks[i + 1]?.type === "Text"
    ) {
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

function Paragraph({ blocks }) {
  const { run } = blocks[0];
  const type = blocks.length > 1 ? "Text" : blocks[0].type;
  return (
    <div
      data-block={type}
      data-run={run}
      data-runs={
        blocks
          .flatMap((b) => b.runs ?? [b.run, b.compare_run].filter(Boolean))
          .join(" ") || undefined
      }
      aria-label={type === "Inference" ? "推断" : undefined}
    >
      <p>
        {blocks.map((block, i) =>
          block.type === "Fact" ? (
            <Fact key={i} block={block} inline={type === "Text"} />
          ) : (
            block.text
          ),
        )}
      </p>
    </div>
  );
}

export default function TeacherAnswer({
  raw,
  runIds,
  results,
  steps,
  onAsk,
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
    <>
      <ToolSteps steps={steps}>
        {results.length > 0 && (
          <>
            {runIds.map((id, index) => {
              const result = results.find((item) => item.query_run_id === id);
              if (!result) return null;
              const run = `r${index + 1}`;
              return (
                <span className="answer-source" data-run={run} key={id}>
                  <Citation run={run} runIds={runIds} />
                  <button
                    type="button"
                    className="ask-run"
                    onClick={() => onAsk(result)}
                  >
                    引用
                  </button>
                </span>
              );
            })}
            {children}
          </>
        )}
      </ToolSteps>
      <div className="teacher-answer" data-kind={answer.kind}>
        {paragraphs(answer.blocks).map((blocks, index) =>
          blocks[0].type === "UI" ? (
            <SurfaceBoundary key={index}>
              <TeacherVisual
                roots={blocks.map((block) => block.node)}
                {...actions}
              />
            </SurfaceBoundary>
          ) : (
            <Paragraph key={index} blocks={blocks} />
          ),
        )}
      </div>
    </>
  );
}
