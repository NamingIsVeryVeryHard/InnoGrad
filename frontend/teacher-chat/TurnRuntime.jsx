import React, {
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import TeacherAnswer from "./TeacherAnswer.jsx";
import { assistantText } from "./field-labels.js";
import { runNotices } from "./useTeacherConversation.js";

const phases = new Map([
  ["thinking", "正在分析问题"],
  ["reasoning", "正在思考"],
  ["querying", "正在查询"],
  ["writing", "正在撰写回答"],
  ["verifying", "正在核对数据"],
  ["revising", "生成中"],
]);

export function previewResults(surface) {
  return surface.bindings.map((binding, i) => ({
    query_run_id: `r${i + 1}`,
    status: "ok",
    applied_query: { domain: binding?.domain },
    items: binding?.items ?? [],
    summary: {
      metrics: binding?.metrics ?? [],
      breakdown: binding?.breakdown ?? [],
    },
  }));
}

function StreamingAnswer({ surface }) {
  const results = previewResults(surface);
  return (
    <div className="bubble assistant" inert>
      <TeacherAnswer
        raw={surface.answer}
        runIds={results.map((result) => result.query_run_id)}
        results={results}
        messages={surface.messages}
        streaming
      />
    </div>
  );
}

function Progress({ runtime, target, inline }) {
  const { preview, status } = runtime;
  const waiting = status === "waiting";
  const text =
    !waiting && typeof preview?.text === "string" ? preview.text : "";
  const surface = !waiting && preview?.surface;
  const steps = runtime.steps ?? [];
  const activity =
    preview?.phase === "querying" &&
    /^[\p{Script=Han}]+$/u.test(runtime.activity) &&
    runtime.activity;
  const completed = steps.filter((step) => step.status === "completed").length;
  const phase = waiting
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
  }, [target, text, phase, surface]);

  if (runtime.disconnected)
    return (
      <div className="runtime-progress" role="status">
        正在重新连接…
      </div>
    );

  return (
    <div className="runtime-progress">
      <span role="status" className="runtime-phase">
        {text || surface ? "生成中" : activity ? "正在" + activity : phase}
        {!waiting &&
          preview?.phase === "querying" &&
          !text &&
          !surface &&
          completed > 0 &&
          ` · 已完成 ${completed} 项查询`}
      </span>
      {surface
        ? !inline && <StreamingAnswer surface={surface} />
        : text && <div className="runtime-text">{assistantText(text)}</div>}
    </div>
  );
}

function applyPreviewDelta(surface, { start, messages, appendText }) {
  if (!surface || start > surface.messages.length)
    throw new Error("Missing preview snapshot");
  const prefix = surface.messages.slice(0, start);
  if (appendText) {
    const last = prefix.at(-1);
    const create = last.createSurface;
    const [root] = create.components;
    prefix[start - 1] = {
      ...last,
      createSurface: {
        ...create,
        components: [{ ...root, text: root.text + appendText }],
      },
    };
  }
  return { ...surface, messages: prefix.concat(messages) };
}

export default function TurnRuntime({
  api,
  monitor,
  progressTarget,
  finishRun,
  onPreview,
}) {
  const { path, record } = monitor ?? {};
  const [runtime, setRuntime] = useState(record);
  const latest = useRef(record);
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState("");
  const status = runtime?.status;
  const ended = status === "finished" || !!runNotices[status];
  const finish = useEffectEvent(finishRun);
  const surface = runtime?.preview?.surface;
  const inline = !record && surface?.messages?.[0]?.version === "1.0";
  useLayoutEffect(() => {
    if (inline) onPreview(surface);
    else if (status !== "finished") onPreview(null);
  }, [inline, surface, onPreview, status]);

  useEffect(() => {
    if (!path || ended) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer;
    let stream;
    function accept(next) {
      if (signal.aborted || next.seq < latest.current?.seq) return;
      if (!latest.current && next.status === "finished") return;
      const previous = latest.current?.preview;
      if (next.preview?.delta) {
        const { delta, ...preview } = next.preview;
        next = {
          ...next,
          preview: {
            ...preview,
            surface: applyPreviewDelta(previous.surface, delta),
          },
        };
      }
      if (
        ["verifying", "revising", "writing"].includes(next.preview?.phase) &&
        !next.preview.surface &&
        (previous?.surface || (!next.preview.text && previous?.text))
      ) {
        next = { ...next, preview: previous };
      }
      latest.current = next;
      setRuntime(latest.current);
      if (next.status === "finished" || runNotices[next.status]) {
        stream?.close();
        if (record) finish(next.status);
        return true;
      }
    }
    function disconnect() {
      const current = latest.current;
      if (!current || current.disconnected) return;
      latest.current = {
        ...current,
        disconnected: true,
        preview: undefined,
      };
      setRuntime(latest.current);
    }
    function connect() {
      const seq = latest.current?.seq;
      if (!Number.isInteger(seq) || !window.EventSource) {
        timer = setTimeout(update, 800);
        return;
      }
      const source = new EventSource(`/api/v1${path}/events?after=${seq}`);
      stream = source;
      const reconnect = () => {
        if (source !== stream) return;
        source.close();
        stream = undefined;
        if (signal.aborted) return;
        disconnect();
        timer = setTimeout(update, 800);
      };
      source.onerror = reconnect;
      source.onmessage = (event) => {
        if (source !== stream) return;
        try {
          accept(JSON.parse(event.data));
        } catch {
          reconnect();
        }
      };
    }
    async function update() {
      try {
        const next = await api(path, {
          cache: "no-store",
          signal,
          ...(stopping && {
            method: "POST",
            body: JSON.stringify({ action: "stop" }),
          }),
        });
        if (signal.aborted) return;
        if (accept(next)) return;
      } catch (failure) {
        if (signal.aborted) return;
        if (stopping) setError("暂时无法停止，请重试。");
        else if (record && [403, 404, 410].includes(failure.status)) {
          finish("interrupted");
          return;
        }
        if (!stopping) disconnect();
      } finally {
        if (stopping && !signal.aborted) setStopping(false);
      }
      if (!stopping) connect();
    }
    if (record && !stopping) connect();
    else void update();
    return () => {
      controller.abort();
      stream?.close();
      clearTimeout(timer);
    };
  }, [api, path, record, stopping, ended]);

  const stoppingRun = stopping || status === "stopping";
  const notice = ended ? runNotices[status] || "正在整理结果…" : "正在停止…";
  return (
    <>
      {runtime &&
        progressTarget &&
        createPortal(
          ended || stoppingRun ? (
            <div role="status" className="runtime-progress">
              {notice}
            </div>
          ) : (
            <Progress
              runtime={runtime}
              target={progressTarget}
              inline={inline}
            />
          ),
          progressTarget,
        )}
      {error && (
        <div className="teacher-status" role="alert">
          {error}
        </div>
      )}
      {!ended && !stoppingRun && (
        <button
          type="button"
          className="stop-query"
          aria-label="停止查询"
          disabled={!runtime}
          onClick={() => {
            setError("");
            setStopping(true);
          }}
        >
          <span aria-hidden="true" />
        </button>
      )}
    </>
  );
}
