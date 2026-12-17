import React, { useEffect, useEffectEvent, useRef, useState } from "react";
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

export default function TurnRuntime({
  api,
  monitor,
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
      latest.current = next;
      setRuntime(next);
      if (next.status === "finished" || runNotices[next.status]) {
        stream?.close();
        if (record) finish(next.status);
        return true;
      }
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
  if (ended)
    return <div role="status">{runNotices[status] || "正在整理结果…"}</div>;
  if (status === "stopping") return <div role="status">正在停止…</div>;

  function steer(event) {
    event.preventDefault();
    if (waiting || action || !message.trim()) return;
    setError("");
    setAction({ action: "steer", message: message.trim() });
  }

  return (
    <div className="teacher-runtime">
      <div role="status">
        {waiting ? <div>正在等待查询…</div> : null}
        {toolSummary(runtime.tools) || (!waiting && "正在分析问题…")}
        {runtime.steering?.length > 0 && (
          <div>已追加 {runtime.steering.length} 条指令</div>
        )}
      </div>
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
          停止
        </button>
      </form>
    </div>
  );
}
