import React from "react";
import { inProgress, previousOffset, requiresAction } from "./useIntakeJobs.js";

const statuses = {
  queued: "已排队",
  running: "处理中",
  needs_input: "待补充",
  done: "已完成",
  partial: "部分完成",
  failed: "处理失败",
  skipped: "已跳过",
  cancelled: "已取消",
};

const purposeTitles = {
  auto: "材料处理",
  paper: "论文材料",
  student_records: "学生档案",
  preview: "材料预览",
};

export function Status({ value }) {
  const tone = requiresAction(value)
    ? "attention"
    : inProgress(value)
      ? "working"
      : "neutral";
  return (
    <span className={`mcp-workspace__status ${tone}`}>
      {statuses[value] ?? "状态待更新"}
    </span>
  );
}

export const jobTitle = (job) =>
  job.title || purposeTitles[job.purpose] || "材料处理";

export function Pages({ paging: { offset, next, go } }) {
  if (!offset && !next) return null;
  return (
    <div className="mcp-workspace__actions">
      <button
        type="button"
        disabled={!offset}
        onClick={() => go(previousOffset(offset))}
      >
        上一页
      </button>
      <button type="button" disabled={!next} onClick={() => go(next)}>
        下一页
      </button>
    </div>
  );
}

export function ReviewOperations({ jobs, loadError, onRefresh, paging }) {
  return (
    <section className="mcp-workspace" aria-labelledby="mcp-title">
      <header className="mcp-workspace__heading">
        <h2 id="mcp-title">Agent 工作台</h2>
        <button type="button" onClick={() => onRefresh()}>
          刷新任务
        </button>
      </header>
      <section className="mcp-workspace__detail">
        <h3>待我处理的审核故障</h3>
        <p className="mcp-workspace__muted">
          技术管理员可处理年度报告审核故障。材料收件需要业务账号授权。
        </p>
        {loadError && <p role="alert">{loadError}</p>}
        {!jobs && !loadError && <p role="status">正在读取任务…</p>}
        {jobs?.length === 0 && <p>暂无待处理故障。</p>}
        <ul>
          {jobs?.map((row) => (
            <li key={row.job_id} className="mcp-workspace__item">
              <strong>{row.error}</strong>
              <small>
                已尝试 {row.attempts} 次 · {row.job_id}
              </small>
            </li>
          ))}
        </ul>
        <Pages paging={paging} />
        <div className="mcp-workspace__actions">
          <a href="#settings">前往系统设置处理故障</a>
        </div>
      </section>
    </section>
  );
}

export function JobInbox({
  jobs,
  loadError,
  selectedId,
  filter,
  onFilter,
  onSelect,
  onRefresh,
  paging,
}) {
  const pending = jobs?.filter((job) => requiresAction(job.status));
  const working = jobs?.filter((job) => inProgress(job.status));
  const open = jobs && [...pending, ...working];
  const filtered = filter === "all" ? jobs : open;

  return (
    <section className="mcp-workspace__inbox" aria-labelledby="mcp-jobs">
      <div className="mcp-workspace__heading">
        <h3 id="mcp-jobs" tabIndex={-1}>
          任务记录
        </h3>
        <button type="button" aria-label="刷新任务" onClick={() => onRefresh()}>
          刷新
        </button>
      </div>
      <div className="mcp-workspace__filters" aria-label="筛选任务">
        <button
          type="button"
          aria-pressed={filter === "open"}
          onClick={() => onFilter("open")}
        >
          未完成{open && `（${open.length}）`}
        </button>
        <button
          type="button"
          aria-pressed={filter === "all"}
          onClick={() => onFilter("all")}
        >
          全部任务
        </button>
      </div>
      {loadError && (
        <p className="mcp-workspace__error" role="alert">
          任务列表加载失败。{loadError}
        </p>
      )}
      {!filtered && !loadError && (
        <p role="status" className="mcp-workspace__muted">
          正在读取任务…
        </p>
      )}
      {filtered?.length === 0 && !loadError && (
        <p className="mcp-workspace__muted">
          {filter === "open" ? "暂无未完成任务。" : "还没有材料处理记录。"}
        </p>
      )}
      {filter === "open" && pending?.length > 0 && (
        <p className="mcp-workspace__muted" role="status">
          {pending.length} 项待我处理
        </p>
      )}
      <ul className="mcp-workspace__job-list" aria-label="材料任务">
        {filtered?.map((job) => (
          <li key={job.job_id}>
            <button
              type="button"
              aria-current={selectedId === job.job_id ? "true" : undefined}
              onClick={() => onSelect(job.job_id)}
            >
              <span>
                <strong>{jobTitle(job)}</strong>
                {job.created_at && (
                  <small>
                    {new Date(job.created_at).toLocaleString("zh-CN")}
                  </small>
                )}
                <small title={job.job_id}>{job.job_id}</small>
              </span>
              <Status value={job.status} />
            </button>
          </li>
        ))}
      </ul>
      <Pages paging={paging} />
    </section>
  );
}
