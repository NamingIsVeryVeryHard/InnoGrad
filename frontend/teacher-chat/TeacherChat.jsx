import React, { useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  Clarification,
  Pagination,
  ResultCard,
  titleFromQuery,
} from "./ResultBlocks.jsx";
import { runIdsFor, useTeacherConversation } from "./useTeacherConversation.js";
import TeacherAnswer from "./TeacherAnswer.jsx";
import AssistantPanel, {
  AssistantMenu,
  conversationTitle,
} from "./AssistantPanel.jsx";
import TurnRuntime from "./TurnRuntime.jsx";

function openTarget(type, id) {
  if (typeof id !== "string" || !/^[A-Za-z0-9-]+$/.test(id)) return;
  if (type === "submission") {
    window.dispatchEvent(
      new CustomEvent("innograd:open-submission", {
        detail: { submissionId: id },
      }),
    );
  } else if (type === "portrait") {
    window.dispatchEvent(
      new CustomEvent("innograd:open-portrait", { detail: { studentId: id } }),
    );
  }
}

function Turn({ turn, cards, canReplay, available, submit, replay, onAsk }) {
  const runIds = useMemo(() => runIdsFor(turn), [turn]);
  const results = useMemo(
    () =>
      (cards ?? []).filter(
        (result) =>
          runIds.includes(result.query_run_id) &&
          (!result.turn_id || result.turn_id === turn.id),
      ),
    [cards, runIds, turn.id],
  );
  if (turn.access_revoked) {
    return (
      <article className="teacher-turn" data-turn-id={turn.id}>
        <div className="bubble assistant">
          查询范围已变更，本轮内容不可查看。
        </div>
      </article>
    );
  }

  const query = turn.resolved_query || results[0]?.applied_query;
  const drilldown = (runId, patch, label) =>
    submit({
      mode: "drilldown_patch",
      parent_run_id: runId,
      patch,
      label,
    });
  const turnPrompt = JSON.stringify(turn.clarification);
  const message =
    turn.displayText ||
    (turn.input_mode === "drilldown_patch" ||
    turn.input_mode === "structured_spec"
      ? titleFromQuery(query, "查看筛选结果")
      : turn.user_message);
  const resultCards = results.map((result) => (
    <React.Fragment key={result.query_run_id}>
      <ResultCard
        result={
          result.clarification &&
          JSON.stringify(result.clarification) === turnPrompt
            ? { ...result, clarification: null }
            : result
        }
        query={result.applied_query || turn.resolved_query}
        userMessage={turn.user_message}
        onDrilldown={(patch, label) =>
          drilldown(result.query_run_id, patch, label)
        }
        onAction={submit}
        onOpen={openTarget}
      />
      <Pagination result={result} onDrilldown={drilldown} />
    </React.Fragment>
  ));

  return (
    <article className="teacher-turn" data-turn-id={turn.id}>
      {message ? <div className="bubble user">{message}</div> : null}
      {turn.pending ? (
        <div className="bubble assistant loading-indicator">正在处理…</div>
      ) : (
        <div className="bubble assistant">
          {turn.fromHistory && results.length > 0 && (
            <small className="history-note">历史查询 · 提问时的结果</small>
          )}
          {turn.assistant_message ? <p>{turn.assistant_message}</p> : null}
          {!turn.answer &&
            !turn.answer_error &&
            !turn.assistant_message &&
            !turn.clarification &&
            !turn.access_revoked &&
            turn.input_mode === "natural_language" &&
            turn.status === "succeeded" && (
              <small>为保护隐私，历史记录不保留助手的文字解读。</small>
            )}
          {turn.answer_error && (
            <p className="answer-error" role="status">
              {turn.answer_error}
            </p>
          )}
          {turn.clarification ? (
            <Clarification
              prompt={turn.clarification}
              hideMessage={
                Array.isArray(turn.answer?.blocks) &&
                turn.answer.blocks.some(
                  (block) =>
                    block?.type === "Text" &&
                    block.text === turn.clarification.message,
                )
              }
              userMessage={turn.user_message}
              onAction={submit}
            />
          ) : null}
          {turn.answer && !canReplay ? (
            <TeacherAnswer
              raw={turn.answer}
              runIds={runIds}
              results={results}
              onDrilldown={drilldown}
              onOpen={openTarget}
              submit={submit}
              onAsk={onAsk}
            >
              {resultCards}
            </TeacherAnswer>
          ) : (
            resultCards
          )}
          {canReplay && runIds.length ? (
            <button
              type="button"
              className="replay-button"
              disabled={!available}
              onClick={() => replay(turn.id)}
            >
              查看本轮结果
            </button>
          ) : null}
          {!results.length && turn.status === "failed" ? (
            <p>本轮查询失败。</p>
          ) : null}
        </div>
      )}
    </article>
  );
}

export function TeacherChat({
  session,
  open,
  wide,
  onWidthChange,
  closeRef,
  onClose,
}) {
  const {
    turns,
    cards,
    selectedId,
    summaries,
    updatingId,
    updateConversation,
    draft,
    setDraft,
    contextRun,
    setContextRun,
    monitor,
    canSteer,
    finishRun,
    viewRun,
    activity,
    available,
    status,
    scrollTarget,
    select,
    refresh,
    submit,
    replay,
  } = useTeacherConversation(session, open);
  const [managing, setManaging] = useState(null);
  const backRef = useRef(null);
  const moreRef = useRef(null);
  const current = summaries.find((item) => item.id === selectedId);
  useLayoutEffect(() => {
    if (managing) backRef.current?.focus();
  }, [managing]);
  function back() {
    setManaging(null);
    moreRef.current?.focus();
  }
  useLayoutEffect(() => setManaging(null), [session, open]);
  const contentRef = useRef(null);
  const messagesRef = useRef(null);
  const inputRef = useRef(null);
  const focusNewChat = useRef(false);
  useLayoutEffect(() => {
    if (focusNewChat.current && available && !managing && selectedId === "") {
      inputRef.current?.focus();
      focusNewChat.current = false;
    }
  }, [available, managing, selectedId, scrollTarget]);
  function ask(result, node) {
    setContextRun({
      id: result.query_run_id,
      label: node.card?.label || result.summary?.headline || "查询结果",
    });
    inputRef.current?.focus();
  }

  useLayoutEffect(() => {
    const content = contentRef.current;
    if (!open || !content) return;
    const messages = messagesRef.current;
    const target = scrollTarget?.turnId
      ? Array.from(messages.children).find(
          (turn) => turn.dataset.turnId === scrollTarget.turnId,
        )
      : messages.lastElementChild;
    content.scrollTop = target
      ? content.scrollTop +
        target.getBoundingClientRect().top -
        content.getBoundingClientRect().top
      : 0;
  }, [open, scrollTarget, managing]);

  function send(event) {
    event.preventDefault();
    submit(draft, undefined, contextRun);
  }

  return (
    <div
      className="teacher-chat"
      data-conversation={selectedId ?? ""}
      onKeyDown={(event) => {
        if (managing && event.key === "Escape") {
          event.stopPropagation();
          back();
        } else if (wide && event.key === "Escape") {
          event.stopPropagation();
          onWidthChange(false);
        }
      }}
    >
      <header className="teacher-toolbar">
        {managing ? (
          <button
            type="button"
            ref={backRef}
            className="toolbar-button"
            aria-label="返回对话"
            onClick={back}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M20 12H4m7-7-7 7 7 7" />
            </svg>
          </button>
        ) : (
          <div className="mark" aria-hidden="true">
            ✦
          </div>
        )}
        <div className="assistant-title">
          <strong>{managing || "InnoGrad Agent"}</strong>
          {!managing && (
            <small>
              {current
                ? `${conversationTitle(current)} · ${current.turn_count || 0} 轮`
                : "学生成果查询"}
            </small>
          )}
        </div>
        <button
          type="button"
          className="toolbar-button"
          aria-label="新对话"
          title="新对话"
          onClick={() => {
            setManaging(null);
            focusNewChat.current = true;
            select("");
          }}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M12 4v16M4 12h16" />
          </svg>
        </button>
        <button
          type="button"
          className="toolbar-button"
          aria-label={wide ? "退出全屏" : "全屏"}
          title={wide ? "退出全屏" : "全屏"}
          onClick={() => onWidthChange(!wide)}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path
              d={
                wide
                  ? "M4 9h5V4m6 0v5h5M4 15h5v5m6 0v-5h5"
                  : "M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5"
              }
            />
          </svg>
        </button>
        <AssistantMenu
          open={open}
          moreRef={moreRef}
          currentId={selectedId}
          summaries={summaries}
          navigate={setManaging}
          select={(id) => {
            setManaging(null);
            select(id);
          }}
        />
        <button
          type="button"
          ref={closeRef}
          onClick={onClose}
          className="close"
          aria-label="收起对话"
        >
          ×
        </button>
      </header>
      {managing && (
        <AssistantPanel
          key={managing}
          page={managing}
          api={session.api}
          summaries={summaries}
          updateConversation={updateConversation}
          updatingId={updatingId}
          busyId={activity || monitor ? selectedId : null}
          select={(id) => {
            setManaging(null);
            select(id);
          }}
          viewRun={(record) => {
            setManaging(null);
            viewRun(record);
          }}
        />
      )}
      <div hidden={managing} className="teacher-content" ref={contentRef}>
        {available && !turns.length ? (
          <div className="teacher-welcome">
            <h2>想了解哪些学生成果？</h2>
            <p>直接输入问题，可指定时间范围、学生或成果类型。</p>
            <p>
              查询仅限你的权限范围。你可以查看数据来源，或引用图表继续追问。
            </p>
          </div>
        ) : null}
        <div
          className="teacher-messages"
          role="log"
          aria-label="成果查询对话"
          ref={messagesRef}
        >
          {turns.map((turn) => (
            <Turn
              key={turn.id}
              turn={turn}
              cards={cards.get(turn.id)}
              canReplay={!cards.has(turn.id)}
              onAsk={ask}
              available={available}
              submit={submit}
              replay={replay}
            />
          ))}
        </div>
        {activity === "loading" || activity === "replaying" ? (
          <p className="teacher-status" role="status">
            {status}
          </p>
        ) : null}
      </div>
      <footer hidden={managing} className="teacher-footer">
        {!activity && status ? (
          <p className="teacher-status" role="status">
            {status}
            {!available && !monitor && (
              <button type="button" onClick={refresh}>
                重试
              </button>
            )}
          </p>
        ) : null}
        {contextRun && (
          <div className="context-run">
            <span>引用 · {contextRun.label}</span>
            <button
              type="button"
              aria-label="取消引用"
              onClick={() => {
                setContextRun(null);
                inputRef.current?.focus();
              }}
            >
              ×
            </button>
          </div>
        )}
        <TurnRuntime
          key={monitor?.path}
          api={session.api}
          monitor={monitor}
          canSteer={canSteer}
          finishRun={finishRun}
        >
          <form onSubmit={send}>
            <textarea
              ref={inputRef}
              aria-label="你的问题"
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (
                  event.key === "Enter" &&
                  !event.shiftKey &&
                  !event.nativeEvent.isComposing
                )
                  send(event);
              }}
              disabled={!available}
              maxLength={2000}
              rows={1}
              placeholder={contextRun ? "继续询问这组数据…" : "输入问题…"}
            />
            <button
              type="submit"
              className="send"
              aria-label={turns.length ? "发送追问" : "发送问题"}
              disabled={!available || !draft.trim()}
            >
              <span aria-hidden="true">↑</span>
            </button>
          </form>
        </TurnRuntime>
      </footer>
    </div>
  );
}
