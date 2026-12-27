import React, { useState } from "react";
import { SubmissionDraft } from "./SubmissionDraft.jsx";
import { Pages, Status, jobTitle } from "./JobInbox.jsx";
import { inProgress } from "./useIntakeJobs.js";

const fieldLabels = {
  student_number: "学号",
  title: "论文题名",
  doi: "DOI",
  article_url: "文章链接",
  contribution: "本人贡献",
  author_order: "本人作者位次",
  author_identity: "本人身份",
};

function ItemReply({ fields, disabled, version, onResolve }) {
  const [empty, setEmpty] = useState(false);
  const [editedAt, setEditedAt] = useState(null);
  const updated = editedAt !== null && editedAt !== version;
  return (
    <form
      className="mcp-workspace__reply"
      onChange={() => setEditedAt(version)}
      onSubmit={(event) => {
        event.preventDefault();
        const form = event.currentTarget;
        const values = new FormData(form);
        const answer = {};
        for (const field of fields) {
          const value = String(values.get(field) || "").trim();
          if (value)
            answer[field] = field === "author_order" ? Number(value) : value;
        }
        setEmpty(!Object.keys(answer).length);
        if (Object.keys(answer).length) {
          setEditedAt(null);
          void onResolve(answer);
        }
      }}
    >
      {fields.map((field) => (
        <label key={field} className="mcp-workspace__field">
          {fieldLabels[field]}
          {field === "contribution" ? (
            <textarea
              name={field}
              rows={3}
              maxLength={4000}
              disabled={disabled}
              required={fields.length === 1}
            />
          ) : field === "author_identity" ? (
            <select
              name={field}
              disabled={disabled}
              required={fields.length === 1}
              defaultValue=""
            >
              <option value="">请选择</option>
              <option value="first_author">第一作者</option>
              <option value="co_first_author">共同第一作者</option>
              <option value="corresponding_author">通讯作者</option>
              <option value="other_author">其他作者</option>
            </select>
          ) : (
            <input
              name={field}
              type={field === "author_order" ? "number" : "text"}
              min={field === "author_order" ? 1 : undefined}
              disabled={disabled}
              required={fields.length === 1}
            />
          )}
        </label>
      ))}
      {empty && (
        <p className="mcp-workspace__error" role="alert">
          请至少补充一项内容。
        </p>
      )}
      {updated && <p role="alert">填写期间任务已有更新，请核对最新问题。</p>}
      <button type="submit" disabled={disabled}>
        {updated ? "核对后提交补充" : "提交补充"}
      </button>
    </form>
  );
}

function Item({ client, item, job, role, disabled, onResolve }) {
  const data = item.data || {};
  const missing = Array.isArray(data.missing) ? data.missing : [];
  const fields = [...new Set(missing)].filter((field) =>
    Object.hasOwn(fieldLabels, field),
  );
  if (
    !fields.length &&
    !data.submission_id &&
    job.purpose !== "preview" &&
    role === "manager"
  )
    fields.push("student_number");
  if (
    !fields.length &&
    (!missing.length || missing.includes("本人贡献")) &&
    role === "student" &&
    data.submission_id
  )
    fields.push("contribution");

  const candidates = Array.isArray(data.candidates)
    ? data.candidates
        .map((candidate) =>
          typeof candidate === "string" ? candidate : candidate?.student_number,
        )
        .filter(Boolean)
    : [];
  return (
    <li className="mcp-workspace__item">
      <div className="mcp-workspace__heading">
        <strong>{item.summary || "处理项"}</strong>
        <Status value={item.status} />
      </div>
      {candidates.length > 0 && <p>候选学号：{candidates.join("、")}</p>}
      {item.status === "needs_input" && fields.length > 0 && (
        <ItemReply
          key={fields.join(",")}
          fields={fields}
          version={job.version}
          disabled={disabled}
          onResolve={(answer) => onResolve(item.key, answer)}
        />
      )}
      {data.submission_id && role === "student" && (
        <SubmissionDraft
          key={data.submission_id}
          client={client}
          data={data}
          disabled={disabled}
          itemStatus={item.status}
        />
      )}
    </li>
  );
}

export function JobDetails({
  client,
  job,
  role,
  loading,
  loadError,
  pause,
  refresh,
  onClose,
  paging,
}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");

  async function run(name, args, success) {
    setPending(true);
    pause(true);
    setError("");
    setFeedback("");
    try {
      await client.write(name, args);
      setFeedback(success);
    } catch (error) {
      if (error.name !== "AbortError") setError(error.message);
    } finally {
      setPending(false);
      pause(false);
      refresh();
    }
  }

  const items = job?.items ?? [];
  const failed =
    items.some((item) => item.status === "failed") || job?.status === "failed";
  const finished = items.filter((item) =>
    ["done", "skipped", "failed"].includes(item.status),
  ).length;
  return (
    <section
      className="mcp-workspace__detail"
      aria-labelledby="mcp-detail-title"
    >
      <div className="mcp-workspace__heading">
        <h3 id="mcp-detail-title" tabIndex={-1}>
          {job ? jobTitle(job) + "详情" : "任务详情"}
        </h3>
        <button type="button" onClick={onClose}>
          返回任务
        </button>
      </div>
      {loadError && (
        <div className="mcp-workspace__actions">
          <p className="mcp-workspace__error" role="alert">
            {loadError}
          </p>
          <button type="button" onClick={() => refresh()}>
            重新读取
          </button>
        </div>
      )}
      {loading && !loadError && <p role="status">正在读取任务…</p>}
      {job && (
        <>
          <div className="mcp-workspace__meta">
            <span>{job.job_id}</span>
            <Status value={job.status} />
          </div>
          {inProgress(job.status) && (
            <div className="mcp-workspace__progress" role="status">
              <progress
                aria-label="后台处理进度"
                max={items.length || 1}
                value={
                  items.length && finished < items.length ? finished : undefined
                }
              />
              <p>
                {items.length > 0
                  ? `已处理 ${finished} / ${items.length} 项`
                  : "后台处理中，可离开页面稍后查看。"}
              </p>
              <button
                type="button"
                disabled={pending}
                onClick={() =>
                  void run(
                    "cancel_job",
                    { job_id: job.job_id, expected_version: job.version },
                    "已请求停止处理。",
                  )
                }
              >
                停止后续处理
              </button>
            </div>
          )}
          {job.error && (
            <p className="mcp-workspace__error" role="alert">
              {job.error}
            </p>
          )}
          {failed && (
            <button
              type="button"
              disabled={pending || inProgress(job.status)}
              onClick={() =>
                void run(
                  "retry_items",
                  { job_id: job.job_id },
                  "已请求重试失败项。",
                )
              }
            >
              重试失败项
            </button>
          )}
          {items.length > 0 && (
            <ul className="mcp-workspace__items" aria-label="处理明细">
              {items.map((item) => (
                <Item
                  key={item.key}
                  client={client}
                  item={item}
                  job={job}
                  role={role}
                  disabled={pending || inProgress(job.status)}
                  onResolve={(key, answer) =>
                    run(
                      "resolve_item",
                      {
                        job_id: job.job_id,
                        key,
                        answer,
                        expected_version: job.version,
                      },
                      "已提交补充，正在更新任务。",
                    )
                  }
                />
              ))}
            </ul>
          )}
          <Pages paging={paging} />
        </>
      )}
      <p className="mcp-workspace__feedback" role="status">
        {feedback}
      </p>
      {error && (
        <p className="mcp-workspace__error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}
