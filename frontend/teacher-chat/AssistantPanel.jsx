import React, { useEffect, useRef, useState } from "react";
import { conversationsPath } from "./useTeacherConversation.js";
import { toolSummary } from "./TurnRuntime.jsx";

const engines = { pi: "Pi", dsh: "DSH", disabled: "未启用" };
const states = {
  queued: "排队中",
  succeeded: "已完成",
  waiting: "等待中",
  running: "运行中",
  stopping: "正在停止",
  finished: "已完成",
  cancelled: "已停止",
  failed: "失败",
  interrupted: "已中断",
};
const defaults = { verbosity: null, presentation: null };
const timestamp = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  month: "numeric",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

export function conversationTitle(item) {
  const title = item?.title;
  if (
    !title ||
    title === "论文查询" ||
    /[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}/i.test(title)
  )
    return "成果查询";
  return title;
}

function Icon({ path }) {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d={path} />
    </svg>
  );
}

export function AssistantMenu({
  open,
  moreRef,
  currentId,
  summaries,
  navigate,
  select,
}) {
  const [shown, show] = useState(false);
  const box = useRef(null);
  const menu = useRef(null);
  useEffect(() => {
    if (!open) show(false);
    if (!shown || !open) return;
    menu.current.querySelector("button").focus({ preventScroll: true });
    function outside(event) {
      if (!event.composedPath().includes(box.current)) show(false);
    }
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("focusin", outside, true);
    return () => {
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("focusin", outside, true);
    };
  }, [shown, open]);

  function dismiss() {
    show(false);
    moreRef.current.focus({ preventScroll: true });
  }
  function keyDown(event) {
    if (!shown) return;
    if (event.key === "Escape") {
      event.stopPropagation();
      dismiss();
      return;
    }
    const buttons = [...menu.current.querySelectorAll("button")].filter(
      (item) => item.getClientRects().length,
    );
    const i = buttons.indexOf(event.target);
    const index = {
      ArrowDown: i + 1,
      ArrowUp: i - 1,
      Home: 0,
      End: buttons.length - 1,
    }[event.key];
    if (typeof index === "number") {
      event.preventDefault();
      buttons[(index + buttons.length) % buttons.length].focus();
    }
  }
  return (
    <div className="assistant-more" ref={box} onKeyDown={keyDown}>
      <button
        type="button"
        className="toolbar-button"
        ref={moreRef}
        aria-label="更多"
        title="更多"
        aria-expanded={shown}
        onClick={() => show(!shown)}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true" fill="currentColor">
          {[5, 12, 19].map((y) => (
            <circle key={y} cx="12" cy={y} r="1.6" />
          ))}
        </svg>
      </button>
      {shown && (
        <nav
          aria-label="助手菜单"
          ref={menu}
          onClick={(event) => {
            if (event.target.closest("button")) dismiss();
          }}
        >
          {summaries.slice(0, 5).map((item) => (
            <button
              key={item.id}
              data-conversation-id={item.id}
              aria-current={currentId === item.id ? "true" : undefined}
              onClick={() => select(item.id)}
            >
              <Icon path="M4 6h16M4 12h16M4 18h10" />
              <span>{conversationTitle(item)}</span>
              <small>
                {item.updated_at && timestamp.format(new Date(item.updated_at))}{" "}
                · {item.turn_count || 0} 轮
              </small>
            </button>
          ))}
          <button onClick={() => navigate("全部历史记录")}>
            <Icon path="M3 4v5h5M3 9a9 9 0 1 1 1 8M12 7v5l3 2" />
            全部历史记录
            <Icon path="m9 6 6 6-6 6" />
          </button>
          <hr />
          <button onClick={() => navigate("运行记录")}>
            <Icon path="M3 12h4l3-8 4 16 3-8h4" />
            运行记录
            <Icon path="m9 6 6 6-6 6" />
          </button>
          <button onClick={() => navigate("偏好设置")}>
            <Icon path="M4 7h6m4 0h6M4 17h2m4 0h10M14 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0M10 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0" />
            偏好设置
            <Icon path="m9 6 6 6-6 6" />
          </button>
        </nav>
      )}
    </div>
  );
}

const pageSize = 50;

function ConversationHistory({
  api,
  select,
  updateConversation,
  updatingId,
  busyId,
}) {
  const [filter, setFilter] = useState({ status: "active", query: "" });
  const [items, setItems] = useState([]);
  const [more, setMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState("");
  const [editing, setEditing] = useState(null);
  const request = useRef(null);
  const archived = filter.status === "archived";

  async function readPage(offset = 0, message = "") {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const { signal } = controller;
    setLoading(true);
    setNotice(message);
    if (!offset) {
      setItems([]);
      setMore(false);
      setEditing(null);
    }
    const path = filter.query
      ? `/teacher-agent/history?q=${encodeURIComponent(filter.query)}`
      : `${conversationsPath}?status=${filter.status}&offset=${offset}&limit=${pageSize + 1}`;
    try {
      const page = await api(path, { signal, cache: "no-store" });
      if (signal.aborted) return;
      const rows = filter.query ? page : page.slice(0, pageSize);
      setItems((previous) => (offset ? [...previous, ...rows] : rows));
      setMore(!filter.query && page.length > pageSize);
    } catch {
      if (!signal.aborted) {
        if (!offset) setItems(null);
        setNotice("未能读取历史记录，请重试。");
      }
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }

  useEffect(() => {
    void readPage();
    return () => request.current?.abort();
  }, [api, filter]);

  async function change(item, patch) {
    const { signal } = request.current;
    setNotice("");
    try {
      const updated = await updateConversation(item, patch);
      if (signal.aborted || !updated) return;
      setEditing(null);
      if (patch.status) {
        setItems((previous) => previous.filter((row) => row.id !== item.id));
        setNotice(archived ? "对话已恢复" : "对话已归档，可在已归档中恢复。");
      } else {
        setItems((previous) =>
          previous.map((row) => (row.id === item.id ? updated : row)),
        );
        setNotice("已重命名");
      }
    } catch (error) {
      if (signal.aborted) return;
      if ([404, 409].includes(error.status)) {
        const message =
          error.message === "查询范围已变更，无法恢复对话"
            ? "查询范围已变更，无法恢复对话。"
            : "对话已变更、正在运行或不可访问，请查看最新记录。";
        void readPage(0, message);
      } else if (patch.title && error.status === 422) {
        setNotice("请检查对话标题，避免包含学生身份信息。");
      } else {
        setNotice("未能更新对话，请重试。");
      }
    }
  }

  return (
    <>
      <div className="history-filters">
        {["active", "archived"].map((status) => (
          <button
            key={status}
            aria-pressed={status === filter.status}
            disabled={!!updatingId}
            onClick={() => setFilter({ status, query: "" })}
          >
            {status === "active" ? "未归档" : "已归档"}
          </button>
        ))}
      </div>
      {!archived && (
        <form
          key={filter.query}
          onSubmit={(event) => {
            event.preventDefault();
            setFilter({
              status: "active",
              query: event.currentTarget.elements.query.value.trim(),
            });
          }}
        >
          <input
            type="search"
            name="query"
            aria-label="搜索对话"
            placeholder="搜索标题或历史问题"
            maxLength={200}
            defaultValue={filter.query}
          />
          <button disabled={!!updatingId}>搜索</button>
          {filter.query && (
            <button
              type="button"
              disabled={!!updatingId}
              onClick={() => setFilter({ status: "active", query: "" })}
            >
              清除
            </button>
          )}
        </form>
      )}
      {notice && <p role="status">{notice}</p>}
      {!loading && items?.length === 0 && !more && (
        <p>
          {archived
            ? "暂无已归档对话"
            : filter.query
              ? "没有找到相关对话"
              : "暂无历史对话"}
        </p>
      )}
      {items?.map((item) => {
        const title = conversationTitle(item);
        const disabled = !!updatingId || loading || item.id === busyId;
        const label = (
          <>
            {title} · {item.turn_count} 轮
            {item.updated_at && (
              <small>{timestamp.format(new Date(item.updated_at))}</small>
            )}
          </>
        );
        return (
          <div
            key={item.id}
            className="history-entry"
            data-conversation-id={item.id}
            role="group"
            aria-label={title}
          >
            {editing === item.id ? (
              <form
                onSubmit={(event) => {
                  event.preventDefault();
                  const title = event.currentTarget.elements.title.value.trim();
                  if (title) void change(item, { title });
                  else setNotice("请输入对话标题。");
                }}
                onKeyDown={(event) => {
                  if (event.key === "Escape") {
                    event.stopPropagation();
                    setEditing(null);
                  }
                }}
              >
                <input
                  autoFocus
                  name="title"
                  aria-label="对话标题"
                  required
                  maxLength={80}
                  defaultValue={title}
                />
                <button disabled={disabled}>保存</button>
                <button
                  type="button"
                  disabled={!!updatingId}
                  onClick={() => setEditing(null)}
                >
                  取消
                </button>
              </form>
            ) : archived ? (
              <>
                <div>{label}</div>
                <button
                  disabled={disabled}
                  onClick={() => change(item, { status: "active" })}
                >
                  恢复
                </button>
              </>
            ) : (
              <>
                <button
                  className="history-open"
                  onClick={() => select(item.id)}
                >
                  {label}
                </button>
                <button disabled={disabled} onClick={() => setEditing(item.id)}>
                  重命名
                </button>
                <button
                  disabled={disabled}
                  onClick={() => change(item, { status: "archived" })}
                >
                  归档
                </button>
              </>
            )}
          </div>
        );
      })}
      {loading && <p role="status">正在读取历史记录…</p>}
      {more && (
        <button
          disabled={loading || !!updatingId}
          onClick={() => readPage(items.length)}
        >
          加载更多
        </button>
      )}
    </>
  );
}

export default function AssistantPanel({
  page,
  api,
  summaries,
  select,
  updateConversation,
  updatingId,
  busyId,
  viewRun,
}) {
  const [harness, setHarness] = useState(null);
  const [preferences, setPreferences] = useState(defaults);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    if (page !== "全部历史记录")
      api("/teacher-agent/harness", { signal, cache: "no-store" })
        .then((data) => {
          if (signal.aborted) return;
          setHarness(data);
          setPreferences(data.preferences ?? defaults);
        })
        .catch(() => {
          if (!signal.aborted) setHarness({});
        });
    return () => controller.abort();
  }, [api, page]);

  async function save(value) {
    setSaving(true);
    setNotice("");
    try {
      const saved = await api("/teacher-agent/preferences", {
        method: "PUT",
        body: JSON.stringify(value),
      });
      setPreferences(saved);
      setNotice(
        saved.verbosity || saved.presentation ? "偏好已保存" : "偏好已清除",
      );
    } catch {
      setNotice("未能更新偏好，请重试。");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="teacher-management" aria-label={page}>
      {page === "全部历史记录" ? (
        <ConversationHistory
          api={api}
          select={select}
          updateConversation={updateConversation}
          updatingId={updatingId}
          busyId={busyId}
        />
      ) : !harness ? (
        <p role="status">正在读取助手设置…</p>
      ) : !harness.runtime ? (
        <p role="status">暂时无法读取助手设置。</p>
      ) : (
        <>
          <h3>
            当前引擎 · <span>{engines[harness.runtime]}</span>
          </h3>
          {page === "运行记录" &&
            Object.keys(harness.reviews ?? {}).length > 0 && (
              <>
                <h3>我的材料审核任务</h3>
                <p>
                  {Object.entries(harness.reviews)
                    .map(
                      ([status, count]) =>
                        `${states[status] ?? "其他"} ${count}`,
                    )
                    .join(" · ")}
                </p>
              </>
            )}
          {page === "偏好设置" ? (
            <>
              <h3>长期偏好</h3>
              <p>仅用于当前账号和角色下的教师对话。本轮要求优先。</p>
              <fieldset disabled={saving}>
                <label>
                  回答详略
                  <select
                    value={preferences.verbosity ?? ""}
                    onChange={(event) =>
                      setPreferences({
                        ...preferences,
                        verbosity: event.target.value || null,
                      })
                    }
                  >
                    <option value="">自动</option>
                    <option value="brief">简洁</option>
                    <option value="detailed">详细</option>
                  </select>
                </label>
                <label>
                  呈现方式
                  <select
                    value={preferences.presentation ?? ""}
                    onChange={(event) =>
                      setPreferences({
                        ...preferences,
                        presentation: event.target.value || null,
                      })
                    }
                  >
                    <option value="">自动</option>
                    <option value="text">文字</option>
                    <option value="chart">图表</option>
                    <option value="table">表格</option>
                  </select>
                </label>
                <button onClick={() => save(preferences)}>保存偏好</button>
                <button onClick={() => save(defaults)}>清除偏好</button>
              </fieldset>
              {notice && <p role="status">{notice}</p>}
            </>
          ) : (
            <>
              <h3>我的最近运行</h3>
              {!harness.runs.length && <p>暂无运行记录</p>}
              {harness.runs.map((item) => (
                <button
                  className="management-row"
                  key={`${item.conversation_id}/${item.key}`}
                  onClick={() =>
                    viewRun({ ...item, can_steer: harness.can_steer })
                  }
                >
                  {states[item.status]} ·{" "}
                  {conversationTitle(
                    summaries.find(
                      (summary) => summary.id === item.conversation_id,
                    ),
                  )}
                  <small>
                    {new Date(item.updated_at).toLocaleString("zh-CN")}{" "}
                    {toolSummary(item.tools)}
                  </small>
                </button>
              ))}
            </>
          )}
        </>
      )}
    </section>
  );
}
