import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { z } from "zod";
import {
  evidencePlace,
  materialField,
  submissionLabel,
} from "../submission-display.js";
import {
  formatDate,
  formatValue,
  labelFor,
  reviewName,
  reviewOpinion,
} from "./field-labels.js";
import type { TeacherApi } from "./query.ts";
import drawerStyles from "./record-drawer.css?inline";

const id = z.string().regex(/^[A-Za-z0-9-]+$/);
const portrait = z.object({
  student_id: id,
  student_name: z.string(),
  notice: z.string().optional(),
  pending_snapshot_count: z.number().optional(),
  counts: z.record(z.number()),
  records: z.array(
    z.object({
      submission_id: id,
      version_id: id,
      version_number: z.number(),
      kind: z.string(),
      archived_at: z.string(),
      facts: z.array(
        z.object({
          field: z.string(),
          value: z.unknown(),
          verification: z.string(),
        }),
      ),
    }),
  ),
});
const submission = z.object({
  id,
  kind: z.string(),
  current_version_id: id.nullable(),
  files: z.array(z.object({ id, name: z.string() })),
  versions: z.array(
    z.object({
      id,
      number: z.number(),
      created_at: z.string(),
      snapshot: z.object({
        form: z.record(z.unknown()),
        file_ids: z.array(id),
      }),
    }),
  ),
  decisions: z.array(
    z.object({
      version_id: id,
      actor_type: z.string(),
      outcome: z.string(),
      opinion: z.string().nullish(),
      ai_job_id: id.nullish(),
    }),
  ),
  ai_jobs: z.array(z.object({ id, version_id: id })).default([]),
});
const report = z.object({
  id,
  version_id: id,
  result: z
    .object({
      checks: z
        .array(
          z.object({
            rule_id: z.string(),
            evidence: z
              .array(
                z.object({
                  file_id: id,
                  quote: z.string(),
                  page_number: z.number().nullish(),
                  paragraph_id: z.string().nullish(),
                }),
              )
              .default([]),
          }),
        )
        .default([]),
    })
    .nullish(),
});

type Target =
  | { type: "portrait"; id: string }
  | { type: "submission"; id: string; versionId?: string };
type Portrait = z.infer<typeof portrait>;
type Submission = z.infer<typeof submission>;

function Student({
  data,
  open,
}: {
  data: Portrait;
  open: (target: Target) => void;
}) {
  const counts = Object.entries(data.counts)
    .filter(([, count]) => count > 0)
    .map(
      ([key, count]) =>
        labelFor(key.replace(/_records$/, ""), undefined) + " " + count,
    );
  return (
    <>
      <h2>{data.student_name}</h2>
      <p>{counts.join(" · ") || "暂无有效归档。"}</p>
      {!!data.pending_snapshot_count && (
        <p>还有 {data.pending_snapshot_count} 条记录等待更新到画像。</p>
      )}
      {data.notice && <p className="drawer-note">{data.notice}</p>}
      {data.records.map((record) => {
        const title = record.facts.find((fact) =>
          [
            "title",
            "competition_name",
            "activity_name",
            "software_name",
            "project_name",
          ].includes(fact.field),
        );
        return (
          <section key={record.version_id}>
            <h3>
              {title
                ? formatValue(title.value)
                : labelFor(record.kind, undefined)}
            </h3>
            <p className="drawer-note">
              {formatDate(record.archived_at)}归档 ·{" "}
              {submissionLabel(record.version_number)} ·{" "}
              {formatValue(record.facts[0]?.verification)}
            </p>
            <dl className="paper-fields">
              {record.facts
                .filter((fact) => fact !== title)
                .map(({ field, value }) => (
                  <Field
                    key={field}
                    field={field}
                    value={value}
                    kind={record.kind}
                  />
                ))}
            </dl>
            <button
              type="button"
              className="record-link"
              onClick={() =>
                open({
                  type: "submission",
                  id: record.submission_id,
                  versionId: record.version_id,
                })
              }
            >
              查看原始材料
            </button>
          </section>
        );
      })}
    </>
  );
}

function Field({
  field,
  value,
  kind,
}: {
  field: string;
  value: unknown;
  kind: string;
}) {
  const display = materialField(field, value, kind);
  return display ? (
    <div>
      <dt>{display[0]}</dt>
      <dd>{display[1]}</dd>
    </div>
  ) : null;
}

function Evidence({
  jobId,
  versionId,
  files,
  api,
}: {
  jobId: string;
  versionId: string;
  files: Submission["files"];
  api: TeacherApi;
}) {
  const [checks, setChecks] = useState<z.infer<typeof report>["result"]>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    api("/ai-jobs/" + jobId, { signal })
      .then((raw) => {
        if (signal.aborted) return;
        const data = report.parse(raw);
        if (data.id !== jobId || data.version_id !== versionId) throw Error();
        setChecks(data.result);
      })
      .catch(() => {
        if (!signal.aborted) setFailed(true);
      });
    return () => controller.abort();
  }, [api, jobId, versionId]);
  if (failed)
    return <p role="status">原文依据暂时无法读取，请重新打开材料。</p>;
  return checks?.checks.flatMap((check) =>
    check.evidence.map((entry, index) => {
      const file = files.find((file) => file.id === entry.file_id);
      return (
        file && (
          <blockquote key={check.rule_id + index}>
            <strong>{reviewName(check.rule_id)}</strong>
            <p>{entry.quote}</p>
            <a href={`/api/v1/files/${file.id}/download`} download>
              {file.name} {evidencePlace(entry)}
            </a>
          </blockquote>
        )
      );
    }),
  );
}

function Material({
  data,
  versionId,
  api,
}: {
  data: Submission;
  versionId?: string;
  api: TeacherApi;
}) {
  const version = data.versions.find(
    (version) => version.id === (versionId ?? data.current_version_id),
  );
  if (!version) return <p role="status">这次提交已不可查看，请重新查询。</p>;
  const files = data.files.filter((file) =>
    version.snapshot.file_ids.includes(file.id),
  );
  const decisions = data.decisions.filter(
    (decision) => decision.version_id === version.id,
  );
  const jobs = data.ai_jobs.filter((job) => job.version_id === version.id);
  const jobId =
    decisions.find((decision) => decision.ai_job_id)?.ai_job_id ??
    jobs.at(-1)?.id;
  return (
    <>
      <h2>{labelFor(data.kind, undefined)} · 材料详情</h2>
      <p className="drawer-note">
        {submissionLabel(version.number)} · {formatDate(version.created_at)}
        {version.id !== data.current_version_id && " · 历史提交"}
      </p>
      <dl className="paper-fields">
        {Object.entries(version.snapshot.form).map(([field, value]) => (
          <Field key={field} field={field} value={value} kind={data.kind} />
        ))}
      </dl>
      <section>
        <h3>证明材料</h3>
        {files.length ? (
          files.map((file) => (
            <p key={file.id}>
              <a href={`/api/v1/files/${file.id}/download`} download>
                {file.name}
              </a>
            </p>
          ))
        ) : (
          <p>这次提交没有附件。</p>
        )}
      </section>
      {(decisions.length > 0 || jobId) && (
        <section>
          <h3>审核依据</h3>
          {decisions.map((decision, index) => (
            <p key={index}>
              {formatValue(decision.actor_type)} ·{" "}
              {formatValue(decision.outcome)} {reviewOpinion(decision)}
            </p>
          ))}
          {jobId && (
            <Evidence
              jobId={jobId}
              versionId={version.id}
              api={api}
              files={files}
            />
          )}
        </section>
      )}
    </>
  );
}

type Content =
  | { type: "portrait"; data: Portrait }
  | { type: "submission"; data: Submission }
  | { type: "error"; message: string };

function Detail({
  target,
  api,
  open,
}: {
  target: Target;
  api: TeacherApi;
  open: (target: Target) => void;
}) {
  const [content, setContent] = useState<Content>();
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const path =
      target.type === "portrait"
        ? `/students/${target.id}/portrait`
        : `/submissions/${target.id}`;
    api(path, { signal })
      .then((raw) => {
        if (signal.aborted) return;
        if (target.type === "portrait") {
          const data = portrait.parse(raw);
          if (data.student_id !== target.id) throw Error();
          setContent({ type: "portrait", data });
        } else {
          const data = submission.parse(raw);
          if (data.id !== target.id) throw Error();
          setContent({ type: "submission", data });
        }
      })
      .catch((error) => {
        if (!signal.aborted)
          setContent({
            type: "error",
            message: [403, 404].includes(error?.status)
              ? "记录已失效或无权查看，请重新查询。"
              : "暂时无法读取，请关闭后重试。",
          });
      });
    return () => controller.abort();
  }, [target, api]);
  if (!content) return <p role="status">正在读取…</p>;
  if (content.type === "error") return <p role="status">{content.message}</p>;
  if (content.type === "portrait")
    return <Student data={content.data} open={open} />;
  return (
    <Material
      data={content.data}
      versionId={target.type === "submission" ? target.versionId : undefined}
      api={api}
    />
  );
}

export function RecordDrawer({
  initial,
  api,
  onClose,
  onNavigate,
}: {
  initial: Target;
  api: TeacherApi;
  onClose: () => void;
  onNavigate: (type: Target["type"], id: string, versionId?: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [target, open] = useState(initial);
  const nested = target !== initial;
  const student = target.type === "portrait";
  const title = student ? "学生画像" : "原始材料";
  useLayoutEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);
  return (
    <dialog
      ref={dialog}
      className="record-drawer"
      aria-label={title}
      onKeyDown={(event) => {
        if (event.key === "Escape") event.stopPropagation();
      }}
      onCancel={(event) => {
        event.preventDefault();
        if (nested) open(initial);
        else onClose();
      }}
    >
      <style>{drawerStyles}</style>
      <div className="drawer-bar">
        {nested && (
          <button
            type="button"
            className="record-link"
            onClick={() => open(initial)}
          >
            返回画像
          </button>
        )}
        <strong>{title}</strong>
        <button
          type="button"
          className="close"
          aria-label="关闭"
          onClick={onClose}
        >
          ×
        </button>
      </div>
      <div className="drawer-body" key={target.type}>
        <Detail target={target} api={api} open={open} />
        <button
          type="button"
          className="agent-link"
          onClick={() => {
            onClose();
            onNavigate(
              target.type,
              target.id,
              target.type === "submission" ? target.versionId : undefined,
            );
          }}
        >
          {student ? "打开完整画像" : "打开材料页面"}
        </button>
      </div>
    </dialog>
  );
}
