import { RecordDrawer } from "./RecordDrawer.tsx";
import { drillResult, resultEnvelope } from "./query.ts";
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
import {
  answerFailure,
  runIdsFor,
  runNotices,
  useTeacherConversation,
} from "./useTeacherConversation.js";
import TeacherAnswer, { Sources } from "./TeacherAnswer.jsx";
import { assistantText } from "./field-labels.js";
import AssistantPanel, {
  AssistantMenu,
  conversationTitle,
} from "./AssistantPanel.jsx";
import TurnRuntime, { previewResults } from "./TurnRuntime.jsx";

function navigateToRecord(type, id, versionId) {
  if (typeof id !== "string" || !/^[A-Za-z0-9-]+$/.test(id)) return;
  if (type === "submission") {
    window.dispatchEvent(
      new CustomEvent("innograd:open-submission", {
        detail: { submissionId: id, versionId },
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
    const id = turn.clientId ?? turn.id;
    const query = turn.resolved_query || cards.get(turn.id)?.[0]?.applied_query;
    const text = turn.access_revoked
      ? ""
      : turn.displayText ||
        (turn.input_mode === "drilldown_patch" ||
        turn.input_mode === "structured_spec"
          ? titleFromQuery(query, "查看筛选结果")
          : turn.user_message?.replace(
              /（选定 student_id=[\w-]+）$/,
              "（已选择学生）",
            ));
    return [
      { id: `${id}-question`, role: "user", content: text || "" },
      {
        id,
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
  api,
}) {
  const [target, setTarget] = useState(null);
  function openTarget(type, id, versionId) {
    setTarget({ type, id, versionId });
  }
  const [view, setView] = useState(null);
  const [notice, setNotice] = useState("");
  const activeRequest = useRef(null);
  const previousViews = useRef([]);

  useLayoutEffect(() => {
    previousViews.current = [];
    setTarget(null);
    setView(null);
    setNotice("");
    return () => activeRequest.current?.abort();
  }, [turn.id, turn.access_revoked, api]);
  const runIds = useMemo(() => runIdsFor(turn), [turn]);
  const results = useMemo(() => {
    const rows = [];
    for (const result of cards ?? []) {
      if (
        !runIds.includes(result.query_run_id) ||
        (result.turn_id && result.turn_id !== turn.id)
      )
        continue;
      if (result.status === "ok") {
        const parsed = resultEnvelope.safeParse(result);
        if (!parsed.success) return null;
        rows.push(parsed.data);
      } else {
        rows.push(result);
      }
    }
    return rows;
  }, [cards, runIds, turn.id]);
  if (turn.access_revoked) {
    return (
      <article className="teacher-turn" data-turn-id={turn.id}>
        <div className="bubble assistant">
          查询范围已变更，本轮内容不可查看。
        </div>
      </article>
    );
  }

  if (!results) {
    return (
      <article className="teacher-turn" data-turn-id={turn.id}>
        <p role="status">查询结果格式有误，请重新查询。</p>
      </article>
    );
  }

  const preview = turn.preview;
  const native = turn.messages?.[0]?.version === "1.0";
  const bindings = preview && previewResults(preview);
  const choosingStudent =
    !runIds.length && turn.clarification?.student_candidates?.length > 0;
  const answer = choosingStudent ? null : turn.answer;
  const hasReply =
    native || preview || answer || turn.assistant_message || turn.clarification;
  const failedWithoutResult =
    turn.status === "failed" && !hasReply && !results.length && !canReplay;
  const answerError = turn.answer_error
    ? answerFailure(turn.answer_error)
    : failedWithoutResult
      ? runNotices.failed
      : "";
  function back() {
    activeRequest.current?.abort();
    setNotice("");
    const previous = previousViews.current.pop();
    setView(previous?.view ?? null);
    previous?.trigger?.focus({ preventScroll: true });
  }

  async function drilldown(runId, action) {
    activeRequest.current?.abort();
    const controller = new AbortController();
    activeRequest.current = controller;
    const key = JSON.stringify([runId, action]);
    const last = previousViews.current.at(-1);
    if (last?.key === key) {
      back();
      return;
    }
    const trigger =
      document.querySelector("#innograd-agent")?.shadowRoot?.activeElement;
    setNotice("正在更新…");
    const region =
      view?.detail?.result.query_run_id === runId ? "detail" : "main";
    try {
      const update = await drillResult(
        api,
        runId,
        action,
        region,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      previousViews.current.push({ view, key, trigger });
      setView((previous) =>
        update.target === "main"
          ? { main: update }
          : { ...previous, detail: update },
      );
      setNotice("");
    } catch (error) {
      if (controller.signal.aborted) return;
      if ([403, 404].includes(error.status)) {
        previousViews.current = [];
        setView(null);
        setNotice("查询范围已变更，请重新查询。");
      } else {
        setNotice("暂时无法更新，请重试。");
      }
    }
  }

  const turnPrompt = JSON.stringify(turn.clarification);
  const renderResult = (result, sourceNumber) => (
    <React.Fragment key={result.query_run_id}>
      <ResultCard
        sourceNumber={sourceNumber}
        result={
          result.clarification &&
          JSON.stringify(result.clarification) === turnPrompt
            ? { ...result, clarification: null }
            : result
        }
        query={result.applied_query || turn.resolved_query}
        userMessage={turn.user_message}
        onDrilldown={(action) => drilldown(result.query_run_id, action)}
        onAction={submit}
        onOpen={openTarget}
      />
      <Pagination result={result} onDrilldown={drilldown} />
    </React.Fragment>
  );

  const actions = {
    renderResult,
    onBack: back,
    onDrilldown: drilldown,
    onOpen: openTarget,
    submit,
  };
  return (
    <article
      className="teacher-turn"
      data-turn-id={turn.id}
      onKeyDown={(event) => {
        if (view && event.key === "Escape") {
          event.stopPropagation();
          back();
        }
      }}
    >
      {target && (
        <RecordDrawer
          initial={target}
          api={api}
          onClose={() => setTarget(null)}
          onNavigate={navigateToRecord}
        />
      )}
      {turn.input_mode !== "drilldown_patch" && (
        <MessageByIndexProvider index={index - 1}>
          <MessagePrimitive.Root className="bubble user">
            <MessagePrimitive.Parts />
          </MessagePrimitive.Root>
        </MessageByIndexProvider>
      )}
      {turn.pending && !preview ? (
        <div className="bubble assistant loading-indicator">正在处理…</div>
      ) : (
        <MessagePrimitive.Root className="bubble assistant">
          {(native || preview) && !canReplay && (
            <TeacherAnswer
              messages={preview?.messages ?? turn.messages}
              runIds={bindings?.map((result) => result.query_run_id) ?? runIds}
              results={bindings ?? results}
              streaming={!!preview}
              api={preview ? undefined : api}
              onOpen={preview ? undefined : openTarget}
            />
          )}
          {!native && turn.fromHistory && results.length > 0 && (
            <small className="history-note">历史查询 · 提问时的结果</small>
          )}
          {turn.assistant_message ? (
            <p>{assistantText(turn.assistant_message)}</p>
          ) : null}
          {turn.fromHistory &&
            !hasReply &&
            !answerError &&
            turn.input_mode === "natural_language" &&
            turn.status === "succeeded" && (
              <small>本轮历史记录未保留助手的文字解读。</small>
            )}
          {answerError && (
            <p className="answer-error" role="status">
              {results.length ? "这次回答未能生成，请重新提问。" : answerError}
            </p>
          )}
          {turn.clarification ? (
            <Clarification
              prompt={turn.clarification}
              hideMessage={
                Array.isArray(answer?.blocks) &&
                answer.blocks.some(
                  (block) =>
                    block?.type === "Text" &&
                    block.text === turn.clarification.message,
                )
              }
              userMessage={turn.user_message}
              onAction={submit}
            />
          ) : null}
          {!native &&
            !answer &&
            !view?.main &&
            (answerError ? (
              <Sources
                sources={results.map((result, index) => ({
                  result,
                  run: `r${index + 1}`,
                }))}
                renderResult={renderResult}
              />
            ) : (
              results.map((result) => renderResult(result))
            ))}
          {notice && (
            <p role="status" className="view-notice">
              {notice}
            </p>
          )}
          {!native && !canReplay && (answer || view) && (
            <TeacherAnswer
              raw={answer}
              runIds={runIds}
              results={results}
              messages={turn.messages}
              view={view}
              {...actions}
            />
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
    monitor,
    updatePreview,
    finishRun,
    viewRun,
    activity,
    runtimeDisabled,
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
    isSendDisabled: !available || runtimeDisabled,
    onNew: async ({ content }) => {
      const text = content.find((part) => part.type === "text")?.text;
      if (text) submit(text);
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
            <strong>{managing || "InnoGrad 智能助手"}</strong>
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
          {available && !runtimeDisabled && !turns.length ? (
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
                          api={session.api}
                          turn={part.data}
                          index={message.index}
                          cards={cards.get(part.data.id)}
                          canReplay={
                            !cards.has(part.data.id) &&
                            runIdsFor(part.data).length > 0
                          }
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
          {runtimeDisabled && !activity && !monitor && (
            <p className="teacher-status" role="status">
              智能问答未启用，请联系管理员检查 Pi 或 DSH
              引擎、模型连接和查询回调配置。
              <button type="button" onClick={refresh}>
                重新检查
              </button>
            </p>
          )}
          <ComposerPrimitive.Root>
            <ComposerPrimitive.Input
              ref={inputRef}
              aria-label="你的问题"
              onChange={(event) => setDraft(event.target.value)}
              disabled={(!available || runtimeDisabled) && !monitor}
              maxLength={2000}
              minRows={1}
              maxRows={5}
              placeholder="发送消息…"
            />
            {monitor ? (
              <TurnRuntime
                key={monitor.path}
                api={session.api}
                monitor={monitor}
                progressTarget={progressTarget}
                onPreview={updatePreview}
                finishRun={finishRun}
              />
            ) : (
              <ComposerPrimitive.Send
                className="send"
                aria-label={turns.length ? "发送追问" : "发送问题"}
                disabled={!available || runtimeDisabled || !draft.trim()}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M12 20V4m-7 7 7-7 7 7" />
                </svg>
              </ComposerPrimitive.Send>
            )}
          </ComposerPrimitive.Root>
        </footer>
      </ThreadPrimitive.Root>
    </AssistantRuntimeProvider>
  );
}
