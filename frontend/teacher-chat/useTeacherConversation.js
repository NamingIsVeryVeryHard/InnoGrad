import { useCallback, useLayoutEffect, useRef, useState } from "react";

export const conversationsPath = "/teacher-agent/conversations";
const conversationPath = (id) =>
  `${conversationsPath}/${encodeURIComponent(id)}`;
const runtimeUrl = (id, key) =>
  `${conversationPath(id)}/turns/${encodeURIComponent(key)}/runtime`;
const activeRun = (item) =>
  ["waiting", "running", "stopping"].includes(item.status);
export const runNotices = {
  failed: "查询失败，请重新提问。",
  cancelled: "查询已停止，可重新提问。",
  interrupted: "查询已中断，请重新提问。",
};
const emptyHistory = { conversation: null, turns: [], cards: new Map() };

function uniqueResults(results, legacy) {
  const seen = new Set();
  return (results ?? (legacy ? [legacy] : [])).filter((result) => {
    if (!result?.query_run_id || seen.has(result.query_run_id)) return false;
    seen.add(result.query_run_id);
    return true;
  });
}

export function runIdsFor(turn) {
  return [
    ...new Set(turn.run_ids ?? (turn.run_id ? [turn.run_id] : [])),
  ].filter(Boolean);
}

function revokedTurn({ id, turn_index }) {
  return { id, turn_index, access_revoked: true };
}

function legacyPrompt(result) {
  return result?.query_run_id ? undefined : result?.clarification;
}

function readHistory(detail) {
  const turns = (detail.turns || []).map((turn) =>
    turn.access_revoked ? revokedTurn(turn) : { ...turn, fromHistory: true },
  );
  const latest = turns.at(-1);
  const cards = new Map();
  for (const turn of turns) {
    const saved = detail.earlier_results?.[turn.id];
    if (!turn.access_revoked && saved?.length) cards.set(turn.id, saved);
  }
  if (latest && !latest.access_revoked) {
    const prompt = legacyPrompt(detail.latest_result);
    if (!latest.clarification && prompt) {
      turns[turns.length - 1] = {
        ...latest,
        clarification: prompt,
      };
    }
    cards.set(
      latest.id,
      uniqueResults(detail.latest_results, detail.latest_result),
    );
  }
  return { conversation: detail.conversation, turns, cards };
}

async function getHistory(request, id) {
  return readHistory(await request(conversationPath(id)));
}

export function useTeacherConversation(session, open) {
  const { api } = session;
  const [history, setHistory] = useState(emptyHistory);
  const [selectedId, setSelectedId] = useState(null);
  const [summaries, setSummaries] = useState([]);
  const [contextRun, setContextRun] = useState(null);
  const [draft, setDraft] = useState("");
  const [monitor, setMonitor] = useState(null);
  const [canSteer, setCanSteer] = useState(false);
  const [updatingId, setUpdatingId] = useState(null);
  const [activity, setActivity] = useState("");
  const [status, setStatus] = useState("");
  const [scrollTarget, setScrollTarget] = useState(null);
  const scopeRef = useRef(null);

  const run = useCallback(
    async (kind, message, work, replace = false) => {
      const scope = scopeRef.current;
      if (!scope || (scope.controller && !replace)) return;
      scope.controller?.abort();
      const controller = new AbortController();
      const { signal } = controller;
      scope.controller = controller;
      setMonitor(null);
      setActivity(kind);
      setStatus(message);
      async function request(path, options) {
        signal.throwIfAborted();
        const data = await api(path, { cache: "no-store", ...options, signal });
        signal.throwIfAborted();
        return data;
      }
      try {
        const notice = await work(scope, request, signal);
        if (!signal.aborted) setStatus(notice || "");
      } catch (error) {
        if (!signal.aborted) setStatus(error.message || "请求失败，请重试。");
      } finally {
        if (scope.controller === controller) {
          scope.controller = null;
          if (!signal.aborted) setActivity("");
        }
      }
    },
    [api],
  );

  const load = useCallback(
    ({ list = false, selected, record } = {}) =>
      run(
        "loading",
        "正在读取最近对话…",
        async (scope, request, signal) => {
          setHistory(emptyHistory);
          setContextRun(null);
          if (selected !== undefined) {
            if (!selected && scope.selected !== "") scope.createKey = null;
            scope.selected = selected;
            setSelectedId(selected);
            setDraft("");
          }
          const [conversations, harness] = await Promise.all([
            list ? request(conversationsPath) : null,
            !record && selected !== ""
              ? request("/teacher-agent/harness").catch(() => null)
              : null,
          ]);
          signal.throwIfAborted();
          if (harness || record?.can_steer != null)
            setCanSteer((record ?? harness)?.can_steer === true);
          const runs = harness?.runs ?? [];
          if (list) {
            setSummaries(conversations ?? []);
            scope.selected ??=
              runs.find(activeRun)?.conversation_id ??
              conversations?.[0]?.id ??
              "";
            setSelectedId(scope.selected);
          }
          if (scope.selected) {
            const fresh = await getHistory(request, scope.selected);
            signal.throwIfAborted();
            if (fresh.conversation.status === "archived") {
              scope.selected = "";
              scope.createKey = null;
              scope.lastWrite = null;
              setSelectedId("");
              setDraft("");
              setSummaries((previous) =>
                previous.filter((entry) => entry.id !== fresh.conversation.id),
              );
              return "此对话已归档，可在全部历史记录中恢复。";
            }
            setHistory(fresh);
            setSummaries((previous) =>
              previous.some((item) => item.id === fresh.conversation.id)
                ? previous.map((item) =>
                    item.id === fresh.conversation.id
                      ? fresh.conversation
                      : item,
                  )
                : [fresh.conversation, ...previous],
            );
          }
          setScrollTarget({});
          const current =
            record ??
            runs.find(
              (item) =>
                item.conversation_id === scope.selected &&
                (activeRun(item) || item.key === scope.lastWrite?.key),
            );
          if (current && activeRun(current)) {
            setMonitor({
              path: runtimeUrl(scope.selected, current.key),
              record: current,
            });
          } else if (current) {
            if (scope.lastWrite?.key === current.key) {
              scope.lastWrite = null;
              if (current.status === "finished") setDraft("");
            }
            return runNotices[current.status];
          }
        },
        true,
      ),
    [run],
  );

  useLayoutEffect(() => {
    if (scopeRef.current?.session !== session) {
      scopeRef.current = {
        session,
        selected: undefined,
        controller: null,
        createKey: null,
        lastWrite: null,
      };
      setCanSteer(false);
      setSelectedId(null);
      setSummaries([]);
      setDraft("");
    }
    const scope = scopeRef.current;
    setUpdatingId(null);
    if (!open) {
      setMonitor(null);
      setContextRun(null);
      setHistory(emptyHistory);
      setSummaries([]);
      setActivity("");
      setStatus("");
      return;
    }
    void load({ list: true });
    return () => {
      scope.controller?.abort();
      scope.controller = null;
      scope.update?.abort();
    };
  }, [load, open, session]);

  const available =
    open &&
    !monitor &&
    !activity &&
    updatingId !== selectedId &&
    (selectedId === "" || history.conversation?.id === selectedId);

  async function updateConversation(item, change) {
    const scope = scopeRef.current;
    const controller = new AbortController();
    scope.update = controller;
    const { signal } = controller;
    setUpdatingId(item.id);
    try {
      const updated = await api(conversationPath(item.id), {
        method: "PATCH",
        signal,
        body: JSON.stringify({
          expected_lock_version: item.lock_version,
          ...change,
        }),
      });
      if (signal.aborted) return;
      const archived = updated.status === "archived";
      setSummaries((previous) => {
        const others = previous.filter((entry) => entry.id !== item.id);
        return archived ? others : [updated, ...others];
      });
      if (scope.selected === item.id) {
        scope.lastWrite = null;
        if (archived) {
          await load({ selected: "" });
        } else {
          setHistory((previous) =>
            previous.conversation?.id === item.id
              ? { ...previous, conversation: updated }
              : previous,
          );
        }
      }
      return updated;
    } catch (error) {
      if (
        error.status === 409 &&
        !signal.aborted &&
        scope.selected === item.id &&
        !scope.controller
      ) {
        void load();
      }
      throw error;
    } finally {
      if (!signal.aborted) setUpdatingId(null);
    }
  }

  const submit = (input, displayLabel, reference) => {
    const text = typeof input === "string" ? input.trim() : "";
    if (
      !available ||
      (!text && !["drilldown_patch", "structured_spec"].includes(input?.mode))
    )
      return;
    const displayText = displayLabel || text || input.label || "查看筛选结果";
    const payload = text ? { mode: "natural_language", message: text } : input;
    if (text && reference) payload.context_run_id = reference.id;
    void run("submitting", "", async (scope, request, signal) => {
      let active = history.conversation;
      let write;
      let writeConfirmed = false;
      setHistory((previous) => ({
        ...previous,
        turns: [
          ...previous.turns,
          {
            id: "pending",
            turn_index: previous.turns.length + 1,
            user_message: displayText,
            pending: true,
          },
        ],
      }));
      setScrollTarget({});

      try {
        if (!active) {
          scope.createKey ||= crypto.randomUUID();
          active = await request(conversationsPath, {
            method: "POST",
            key: scope.createKey,
            body: JSON.stringify({ domain: "paper" }),
          });
          scope.createKey = null;
          scope.selected = active.id;
          setSelectedId(active.id);
          setHistory((previous) => ({ ...previous, conversation: active }));
          setSummaries((previous) => [
            active,
            ...previous.filter((item) => item.id !== active.id),
          ]);
        }
        const path = `${conversationPath(active.id)}/turns`;
        const signature = JSON.stringify([path, payload]);
        if (scope.lastWrite?.signature !== signature) {
          scope.lastWrite = {
            signature,
            key: crypto.randomUUID(),
            body: JSON.stringify({
              expected_lock_version: active.lock_version,
              input: payload,
            }),
          };
        }
        write = scope.lastWrite;
        if (text) setMonitor({ path: runtimeUrl(active.id, write.key) });
        const reply = await request(path, {
          method: "POST",
          key: write.key,
          body: write.body,
        });
        setMonitor(null);
        writeConfirmed = true;
        setContextRun(null);
        const needsHistory =
          reply.conversation_lock_version !== active.lock_version + 1 ||
          history.turns.some((turn) => turn.id === reply.turn.id);
        if (needsHistory) {
          const fresh = await getHistory(request, active.id);
          signal.throwIfAborted();
          const savedIndex = fresh.turns.findIndex(
            (item) => item.id === reply.turn.id,
          );
          const saved = fresh.turns[savedIndex];
          if (saved && reply.turn.access_revoked) {
            fresh.turns[savedIndex] = revokedTurn(saved);
            fresh.cards.delete(saved.id);
          } else if (
            saved &&
            !saved.access_revoked &&
            !fresh.cards.has(saved.id)
          ) {
            fresh.cards.set(
              saved.id,
              uniqueResults(reply.results, reply.result),
            );
          }
          setHistory(fresh);
          setSummaries((previous) => [
            fresh.conversation,
            ...previous.filter((item) => item.id !== active.id),
          ]);
          scope.lastWrite = null;
          if (text)
            setDraft((previous) => (previous.trim() === text ? "" : previous));
          setScrollTarget({ turnId: saved?.id });
          return;
        }
        const turn = reply.turn.access_revoked
          ? revokedTurn(reply.turn)
          : {
              ...reply.turn,
              displayText,
              clarification:
                reply.turn.clarification ?? legacyPrompt(reply.result),
            };
        const conversation = {
          ...active,
          lock_version: reply.conversation_lock_version,
          turn_count: Math.max(active.turn_count || 0, turn.turn_index),
          updated_at:
            reply.turn.turn_index >= (active.turn_count || 0)
              ? (reply.turn.created_at ?? active.updated_at)
              : active.updated_at,
        };
        scope.lastWrite = null;
        setHistory((previous) => {
          const turns = previous.turns.filter((item) => !item.pending);
          const saved = turns.findIndex((item) => item.id === turn.id);
          if (saved < 0) turns.push(turn);
          else turns[saved] = turn;
          const cards = new Map(previous.cards);
          if (turn.access_revoked) cards.delete(turn.id);
          else cards.set(turn.id, uniqueResults(reply.results, reply.result));
          return { conversation, turns, cards };
        });
        setSummaries((previous) => [
          conversation,
          ...previous.filter((item) => item.id !== conversation.id),
        ]);
        if (text)
          setDraft((previous) => (previous.trim() === text ? "" : previous));
        setScrollTarget({});
      } catch (error) {
        if (signal.aborted) throw error;
        setMonitor(null);
        if (!writeConfirmed && error.status >= 400 && error.status < 500) {
          if (write) scope.lastWrite = null;
          else scope.createKey = null;
        }
        setHistory(emptyHistory);
        if (error.status === 401) setContextRun(null);
        if (active && error.status !== 401) {
          const fresh = await getHistory(request, active.id).catch(() => null);
          signal.throwIfAborted();
          const source =
            reference &&
            fresh?.turns.find(
              (turn) =>
                !turn.access_revoked && runIdsFor(turn).includes(reference.id),
            );
          setContextRun(
            source
              ? {
                  id: reference.id,
                  label: `第 ${source.turn_index} 轮查询结果`,
                }
              : null,
          );
          if (fresh) {
            setHistory(fresh);
            setSummaries((previous) =>
              previous.map((item) =>
                item.id === active.id ? fresh.conversation : item,
              ),
            );
            setScrollTarget({});
          }
        }
        throw error;
      }
    });
  };

  const replay = (turnId) => {
    if (!available || !history.conversation) return;
    void run(
      "replaying",
      "正在读取本轮结果…",
      async (scope, request, signal) => {
        setHistory(emptyHistory);
        setContextRun(null);
        const fresh = await getHistory(request, scope.selected);
        signal.throwIfAborted();
        const turn = fresh.turns.find((item) => item.id === turnId);
        if (!turn || turn.access_revoked || fresh.cards.has(turnId)) {
          setHistory(fresh);
          setScrollTarget({ turnId: turn?.id });
          return;
        }
        try {
          const ids = runIdsFor(turn);
          const outcomes = await Promise.allSettled(
            ids.map((id) =>
              request(`/teacher-agent/runs/${encodeURIComponent(id)}`),
            ),
          );
          signal.throwIfAborted();
          const errors = outcomes
            .filter((outcome) => outcome.status === "rejected")
            .map((outcome) => outcome.reason);
          const error =
            errors.find(({ status }) => status === 401 || status === 403) ??
            errors.find(({ status }) => status === 404) ??
            errors[0];
          if (error) throw error;
          fresh.cards.set(
            turnId,
            uniqueResults(
              outcomes.flatMap(({ value }, index) =>
                value?.query_run_id === ids[index] ? [value] : [],
              ),
            ),
          );
          setHistory(fresh);
          setScrollTarget({ turnId });
        } catch (error) {
          if (signal.aborted) throw error;
          if (error.status === 404) {
            fresh.turns = fresh.turns.map((item) =>
              item.id === turnId ? revokedTurn(item) : item,
            );
            fresh.cards.delete(turnId);
          }
          if (error.status !== 401 && error.status !== 403) {
            setHistory(fresh);
            setScrollTarget({ turnId });
          }
          throw error;
        }
      },
    );
  };

  return {
    ...history,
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
    viewRun: (record) => load({ selected: record.conversation_id, record }),
    finishRun: (ended) =>
      load({ record: { ...monitor.record, status: ended } }),
    activity,
    available,
    status,
    scrollTarget,
    select: (id) => load({ selected: id }),
    refresh: () => load({ list: true }),
    submit,
    replay,
  };
}
