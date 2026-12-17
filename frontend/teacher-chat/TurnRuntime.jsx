import React, {
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { runNotices } from "./useTeacherConversation.js";

const toolLabels = new Map([
  ["query_papers", "查询论文"],
  ["list_papers", "查询论文明细"],
  ["summarize_papers", "统计论文"],
  ["get_student_portrait", "查看学生画像"],
  ["list_software_copyrights", "查询软件著作权"],
  ["list_research_projects", "查询科研项目"],
  ["list_competitions", "查询竞赛"],
  ["list_academic_exchanges", "查询学术交流"],
  ["summarize_scholarships", "统计奖学金"],
  ["list_scholarships", "查询奖学金明细"],
]);

export function toolSummary(tools = []) {
  return tools.map((name) => toolLabels.get(name) ?? "查询成果").join(" → ");
}

const phases = new Map([
  ["thinking", "正在分析问题"],
  ["reasoning", "正在思考"],
  ["querying", "正在查询"],
  ["writing", "正在撰写回答"],
  ["verifying", "正在核对数据"],
  ["revising", "正在修订回答"],
]);
const stepLabels = new Map([
  ["running", "进行中"],
  ["completed", "已完成"],
  ["retry", "重试"],
  ["clarification", "需要补充信息"],
  ["failed", "未完成"],
]);

export function ToolSteps({ steps = [], label, children }) {
  if (!steps.length && !children) return null;
  return (
    <details
      className={
        children ? "runtime-steps visual-evidence-toggle" : "runtime-steps"
      }
    >
      <summary>
        {!label && (
          <svg
            viewBox="0 0 24 24"
            width="16"
            height="16"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.8"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="m14 8-5-5a8 8 0 0 1 10 10l-3-3-10 10a1.5 1.5 0 1 1-2-2Z" />
          </svg>
        )}
        {label ? (
          <>
            {label}
            <span>{steps.length} 步</span>
          </>
        ) : steps.length ? (
          `已调用 ${steps.length} 次工具`
        ) : (
          "查看来源"
        )}
      </summary>
      {steps.length > 0 && (
        <ol aria-label="执行步骤">
          {steps.map(({ tool, status }, index) => (
            <li key={index}>
              <span>{toolLabels.get(tool) ?? "查询成果"}</span>
              <span>{stepLabels.get(status) ?? "状态未知"}</span>
            </li>
          ))}
        </ol>
      )}
      {children}
    </details>
  );
}

function Progress({ runtime, target }) {
  const { preview, steps, tools, status } = runtime;
  const waiting = status === "waiting";
  const text =
    !waiting && typeof preview?.text === "string" ? preview.text : "";
  const phase =
    preview?.phase === "thinking" && steps?.length
      ? "正在整理结果"
      : waiting
        ? "正在等待查询…"
        : (phases.get(preview?.phase) ?? "正在分析问题…");
  const follow = useRef(true);
  useLayoutEffect(() => {
    const content = target.parentElement;
    function track() {
      follow.current =
        content.scrollHeight - content.scrollTop - content.clientHeight < 32;
    }
    content.addEventListener("scroll", track);
    return () => content.removeEventListener("scroll", track);
  }, [target]);
  useLayoutEffect(() => {
    if (follow.current)
      target.parentElement.scrollTop = target.parentElement.scrollHeight;
  }, [target, text, phase, steps?.length]);

  if (runtime.disconnected)
    return (
      <div className="runtime-progress" role="status">
        正在重新连接…
      </div>
    );

  const label = (
    <span role="status" className="runtime-phase">
      {text ? "生成中" : phase}
    </span>
  );
  return (
    <div className="runtime-progress">
      {steps?.length ? (
        <ToolSteps steps={steps} label={label} />
      ) : (
        <>
          {waiting || preview || !tools?.length ? label : null}
          {!!tools?.length && <div>{toolSummary(tools)}</div>}
        </>
      )}
      {text && <div className="runtime-text">{text}</div>}
    </div>
  );
}

export default function TurnRuntime({
  api,
  monitor,
  progressTarget,
  canSteer,
  finishRun,
  children,
}) {
  const { path, record } = monitor ?? {};
  const [runtime, setRuntime] = useState(record);
  const latest = useRef(record);
  const [message, setMessage] = useState("");
  const [action, setAction] = useState(null);
  const [error, setError] = useState("");
  const status = runtime?.status;
  const waiting = status === "waiting";
  const ended = status === "finished" || !!runNotices[status];
  const finish = useEffectEvent(finishRun);

  useEffect(() => {
    if (!path || ended) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer;
    let stream;
    function accept(next) {
      if (signal.aborted || next.seq < latest.current?.seq) return;
      if (!latest.current && next.status === "finished") return;
      // SSE snapshots omit the steering list returned by the runtime endpoint.
      latest.current = { steering: latest.current?.steering, ...next };
      setRuntime(latest.current);
      if (next.status === "finished" || runNotices[next.status]) {
        stream?.close();
        if (record) finish(next.status);
        return true;
      }
    }
    function disconnect() {
      const current = latest.current;
      if (!current?.preview && !current?.steps) return;
      latest.current = {
        ...current,
        disconnected: true,
        preview: undefined,
        steps: undefined,
      };
      setRuntime(latest.current);
    }
    function connect() {
      const seq = latest.current?.seq;
      if (!Number.isInteger(seq) || !window.EventSource) {
        timer = setTimeout(update, 800);
        return;
      }
      stream = new EventSource(`/api/v1${path}/events?after=${seq}`);
      const reconnect = () => {
        stream.close();
        if (signal.aborted) return;
        disconnect();
        timer = setTimeout(update, 800);
      };
      stream.onerror = reconnect;
      stream.onmessage = (event) => {
        let next;
        try {
          next = JSON.parse(event.data);
        } catch {
          reconnect();
          return;
        }
        accept(next);
      };
    }
    async function update() {
      try {
        const next = await api(path, {
          cache: "no-store",
          signal,
          ...(action && { method: "POST", body: JSON.stringify(action) }),
        });
        if (signal.aborted) return;
        if (action?.action === "steer") setMessage("");
        if (accept(next)) return;
      } catch (failure) {
        if (signal.aborted) return;
        if (!action) disconnect();
        if (action)
          setError(
            action.action === "stop"
              ? "暂时无法停止，请重试。"
              : failure.status === 422
                ? "追加内容已达上限，请在下一轮继续。"
                : "暂时无法追加，请重试。",
          );
        else if (record && [403, 404, 410].includes(failure.status)) {
          finish("interrupted");
          return;
        }
      } finally {
        if (action && !signal.aborted) setAction(null);
      }
      if (!action) connect();
    }
    if (record && !action) connect();
    else void update();
    return () => {
      controller.abort();
      stream?.close();
      clearTimeout(timer);
    };
  }, [api, path, record, action, ended]);

  if (!runtime) return children;
  if (ended || status === "stopping" || action?.action === "stop") {
    const notice = ended ? runNotices[status] || "正在整理结果…" : "正在停止…";
    const message = (
      <div role="status" className="runtime-progress">
        {notice}
      </div>
    );
    return progressTarget ? createPortal(message, progressTarget) : message;
  }

  function steer(event) {
    event.preventDefault();
    if (waiting || action || !message.trim()) return;
    setError("");
    setAction({ action: "steer", message: message.trim() });
  }

  return (
    <div className="teacher-runtime">
      {progressTarget &&
        createPortal(
          <Progress runtime={runtime} target={progressTarget} />,
          progressTarget,
        )}
      {runtime.steering?.length > 0 && (
        <div role="status">已追加 {runtime.steering.length} 条指令</div>
      )}
      {error && <div role="alert">{error}</div>}
      <form onSubmit={steer}>
        {canSteer && runtime.can_steer !== false && (
          <>
            <textarea
              aria-label="追加指令"
              placeholder="补充查询要求…"
              value={message}
              onChange={(event) => setMessage(event.target.value)}
              rows={1}
              maxLength={2000}
              disabled={!!action}
            />
            <button
              type="submit"
              aria-label="追加指令"
              disabled={waiting || !!action || !message.trim()}
            >
              追加
            </button>
          </>
        )}
        <button
          type="button"
          aria-label="停止查询"
          disabled={!!action}
          onClick={() => {
            setError("");
            setAction({ action: "stop" });
          }}
        >
          <span aria-hidden="true" />
        </button>
      </form>
    </div>
  );
}
