import React, { useEffect, useRef, useState } from "react";
import { materialField } from "../submission-display.js";

export function SubmissionDraft({ client, data, disabled, itemStatus }) {
  const [latest, setLatest] = useState(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [revoked, setRevoked] = useState(false);
  const editorOpened = useRef(false);
  const id = data.submission_id;

  useEffect(() => {
    let request;
    async function readDraft() {
      request?.abort();
      request = new AbortController();
      const { signal } = request;
      try {
        const result = await client.call(
          "get_submission",
          { submission_id: id },
          signal,
        );
        if (!signal.aborted) {
          setLatest(result);
          setRevoked(false);
        }
      } catch (error) {
        if (!signal.aborted && [403, 404].includes(error.status))
          setRevoked(true);
      }
    }
    if (itemStatus === "done") void readDraft();
    function onFocus() {
      if (!editorOpened.current) return;
      editorOpened.current = false;
      void readDraft();
    }
    window.addEventListener("focus", onFocus);
    return () => {
      request?.abort();
      window.removeEventListener("focus", onFocus);
    };
  }, [client, id, itemStatus, data.lock_version]);

  if (revoked) return <p role="alert">当前无法访问这份论文，请刷新任务。</p>;
  const current =
    latest && latest.lock_version >= data.lock_version ? latest : data;
  const editable =
    !current.status || ["draft", "returned"].includes(current.status);
  const version = current.lock_version;
  const form = current.draft?.form ?? current.form ?? data.form ?? {};
  const fields = Object.entries(form)
    .map(([key, value]) => materialField(key, value, "paper"))
    .filter(Boolean);
  const params = new URLSearchParams({ record: id });
  if (editable) params.set("edit", "1");
  const href = `?${params}#${editable ? "tasks" : "papers"}`;

  async function requestConfirmation(event) {
    const trigger = event.currentTarget;
    setError("");
    setPending(true);
    try {
      const result = await client.write("submit_for_review", {
        submission_id: id,
        expected_version: version,
      });
      if (!trigger.isConnected) return;
      if (result.status !== "confirmation_required" || !result.confirmation_url)
        throw new Error("未收到本人确认链接，请刷新任务。");
      const target = new URL(result.confirmation_url, location.href);
      if (
        target.origin !== location.origin ||
        !["http:", "https:"].includes(target.protocol)
      )
        throw new Error("确认链接不属于当前工作台，请刷新任务。");
      location.assign(target.href);
    } catch (error) {
      if (error.name !== "AbortError") setError(error.message);
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="mcp-workspace__draft">
      <h4>{editable ? "论文草稿" : "论文申报记录"}</h4>
      <dl>
        {fields.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <div className="mcp-workspace__actions">
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          onClick={() => {
            editorOpened.current = true;
          }}
        >
          {editable ? "编辑论文草稿" : "查看申报记录"} ↗
        </a>
        {editable && itemStatus === "done" && Number.isInteger(version) && (
          <button
            className="mcp-workspace__primary"
            type="button"
            disabled={disabled || pending}
            onClick={requestConfirmation}
          >
            {pending ? "正在打开确认页…" : "确认提交"}
          </button>
        )}
      </div>
      {error && (
        <p className="mcp-workspace__error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
