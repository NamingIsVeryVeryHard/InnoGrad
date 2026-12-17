import React, { useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  MessageByIndexProvider,
  MessagePrimitive,
  ThreadPrimitive,
  useExternalStoreRuntime,
} from "@assistant-ui/react";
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
import TurnRuntime, { ToolSteps } from "./TurnRuntime.jsx";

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

function threadMessages(turns, cards) {
  return turns.flatMap((turn) => {
    const query = turn.resolved_query || cards.get(turn.id)?.[0]?.applied_query;
    const text = turn.access_revoked
      ? ""
      : turn.displayText ||
        (turn.input_mode === "drilldown_patch" ||
        turn.input_mode === "structured_spec"
          ? titleFromQuery(query, "查看筛选结果")
          : turn.user_message);
    return [
      { id: `${turn.id}-question`, role: "user", content: text || "" },
      {
        id: turn.id,
        role: "assistant",
        content: [{ type: "data", name: "reply", data: turn }],
        status: turn.pending
          ? { type: "running" }
          : { type: "complete", reason: "stop" },
      },
    ];
  });
}

const convertMessage = (message) => message;

function Turn({
  turn,
  index,
  cards,
  canReplay,
  available,
  submit,
  replay,
  onAsk,
}) {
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

  const drilldown = (runId, patch, label) =>
    submit({
      mode: "drilldown_patch",
      parent_run_id: runId,
      patch,
      label,
    });
  const turnPrompt = JSON.stringify(turn.clarification);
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
      <MessageByIndexProvider index={index - 1}>
        <MessagePrimitive.Root className="bubble user">
          <MessagePrimitive.Parts />
        </MessagePrimitive.Root>
      </MessageByIndexProvider>
      {turn.pending ? (
        <div className="bubble assistant loading-indicator">正在处理…</div>
      ) : (
        <MessagePrimitive.Root className="bubble assistant">
          {!turn.answer && turn.fromHistory && results.length > 0 && (
            <small className="history-note">历史查询 · 提问时的结果</small>
          )}
          {!turn.answer && <ToolSteps steps={turn.steps} />}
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
              steps={turn.steps}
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
        </MessagePrimitive.Root>
      )}
    </article>
  );
}

export function TeacherChat({ session, open, wide, onWidthChange, onClose }) {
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
  const closeRef = useRef(null);
  useLayoutEffect(() => {
    setManaging(null);
    if (open) closeRef.current?.focus();
  }, [session, open]);
  const contentRef = useRef(null);
  const [progressTarget, setProgressTarget] = useState(null);
  const messagesRef = useRef(null);
  const inputRef = useRef(null);
  const focusNewChat = useRef(false);
  useLayoutEffect(() => {
    if (focusNewChat.current && available && !managing && selectedId === "") {
      inputRef.current?.focus();
      focusNewChat.current = false;
    }
  }, [available, managing, selectedId, scrollTarget]);
  function ask(result) {
    setContextRun({
      id: result.query_run_id,
      label: result.summary?.headline || "查询结果",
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

  const messages = useMemo(() => threadMessages(turns, cards), [turns, cards]);
  const runtime = useExternalStoreRuntime({
    messages,
    convertMessage,
    isRunning: !!monitor,
    isSendDisabled: !available,
    onNew: async ({ content }) => {
      const text = content.find((part) => part.type === "text")?.text;
      if (text) submit(text, undefined, contextRun);
    },
  });
  useLayoutEffect(() => {
    if (available && runtime.thread.composer.getState().text !== draft)
      runtime.thread.composer.setText(draft);
  }, [runtime, available, draft]);

  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadPrimitive.Root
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
          <div
            className="assistant-title"
            title={
              !managing && current
                ? `${conversationTitle(current)} · ${current.turn_count || 0} 轮`
                : undefined
            }
          >
            <strong>{managing || "InnoGrad Agent"}</strong>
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
              <h2>有什么可以帮你？</h2>
            </div>
          ) : null}
          <div
            className="teacher-messages"
            role="log"
            aria-label="成果查询对话"
            ref={messagesRef}
          >
            <ThreadPrimitive.Messages>
              {({ message }) =>
                message.role === "assistant" && (
                  <MessagePrimitive.Parts>
                    {({ part }) =>
                      part.type === "data" && (
                        <Turn
                          turn={part.data}
                          index={message.index}
                          cards={cards.get(message.id)}
                          canReplay={
                            !cards.has(message.id) &&
                            runIdsFor(part.data).length > 0
                          }
                          onAsk={ask}
                          available={available}
                          submit={submit}
                          replay={replay}
                        />
                      )
                    }
                  </MessagePrimitive.Parts>
                )
              }
            </ThreadPrimitive.Messages>
          </div>
          <div ref={setProgressTarget} />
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
            progressTarget={progressTarget}
            canSteer={canSteer}
            finishRun={finishRun}
          >
            <ComposerPrimitive.Root>
              <ComposerPrimitive.Input
                ref={inputRef}
                aria-label="你的问题"
                onChange={(event) => setDraft(event.target.value)}
                disabled={!available}
                maxLength={2000}
                minRows={1}
                maxRows={5}
                placeholder={contextRun ? "继续询问这组数据…" : "发送消息…"}
              />
              <ComposerPrimitive.Send
                className="send"
                aria-label={turns.length ? "发送追问" : "发送问题"}
                disabled={!available || !draft.trim()}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M12 20V4m-7 7 7-7 7 7" />
                </svg>
              </ComposerPrimitive.Send>
            </ComposerPrimitive.Root>
          </TurnRuntime>
        </footer>
      </ThreadPrimitive.Root>
    </AssistantRuntimeProvider>
  );
}
