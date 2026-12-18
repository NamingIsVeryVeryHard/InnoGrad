import React from "react";
import { groupAction, metricAction } from "./answer.js";
import {
  applicationFilterLabels,
  calendarDate,
  formatDate,
  formatValue,
  labelFor,
} from "./field-labels.js";

const publicationDates = {
  submitted: "submission_date",
  accepted: "acceptance_date",
  published: "publication_date",
};
const resourcePaths = {
  submission: /^\/api\/v1\/submissions\/([A-Za-z0-9-]+)$/,
  portrait: /^\/api\/v1\/students\/([A-Za-z0-9-]+)\/portrait$/,
  file: /^\/api\/v1\/files\/([A-Za-z0-9-]+)\/download$/,
};

function validId(value, allowed = /[^A-Za-z0-9-]/) {
  return typeof value === "string" && value.length > 0 && !allowed.test(value);
}

export function runAnchor(id) {
  return validId(id, /[^A-Za-z0-9_-]/) ? `agent-run-${id}` : undefined;
}

function appliedQuery(result, query) {
  return result?.applied_query ?? query ?? result?.resolved_query;
}

function filterValue(filter) {
  if (filter.field !== "year") return formatValue(filter.value);
  const values = Array.isArray(filter.value) ? filter.value : [filter.value];
  return values
    .map((value) => `${String(value).replace(/[级年]$/, "")}级`)
    .join("、");
}

function rangeText(range) {
  if (!range?.from || !range.to) return "";
  if (
    /^\d{4}-01-01$/.test(range.from) &&
    range.to === `${range.from.slice(0, 4)}-12-31`
  ) {
    return `${range.from.slice(0, 4)}年`;
  }
  if (range.from === range.to) return formatDate(range.from);
  return `${formatDate(range.from)}至${formatDate(range.to)}`;
}

export function titleFromQuery(query, fallback = "查询结果") {
  const filters = query?.filters ?? [];
  const period = rangeText(query?.time_range);
  const parts = period ? [period] : [];
  for (const filter of filters) {
    if (
      ["year", "degree", "publication_status", "review_status"].includes(
        filter.field,
      )
    ) {
      parts.push(filterValue(filter));
    }
    if (filter.field === "student_name")
      parts.push(
        `${filterValue(filter)}的${query.domain === "paper" ? "论文" : labelFor(query.domain) || "查询结果"}`,
      );
  }
  if (query?.domain === "scholarship")
    parts.push(
      query.distinct_subject === "applicant" ? "申请学生" : "奖学金申请",
      ...applicationFilterLabels(query),
    );
  if (query?.distinct_subject === "student" && query.operation === "list")
    parts.push("学生名单");
  return parts.join(" · ") || fallback;
}

export function SafeLink({
  type,
  url,
  expectedId,
  children,
  onOpen,
  className = "agent-link",
  fallback = null,
}) {
  if (expectedId != null && !validId(expectedId)) return fallback;
  let id = expectedId;
  if (url != null && url !== "") {
    const match =
      typeof url === "string" ? url.match(resourcePaths[type]) : null;
    if (!match || match[0] !== url || (id != null && id !== match[1]))
      return fallback;
    id = match[1];
  }
  if (type === "file") {
    return id && url ? <a href={url}>{children}</a> : null;
  }
  if (!id) return fallback;
  return (
    <button
      type="button"
      className={className}
      onClick={() => onOpen?.(type, id)}
    >
      {children}
    </button>
  );
}

export const materialNames = new Set([
  "title",
  "task_title",
  "competition_name",
  "software_name",
  "project_name",
  "activity_name",
  "presentation_title",
]);

export function submissionLabels(items) {
  const groups = new Map();
  for (const { title, submission_id: id } of items) {
    if (!title || !validId(id)) continue;
    if (!groups.has(title)) groups.set(title, new Set());
    groups.get(title).add(id);
  }
  const labels = new Map();
  for (const ids of groups.values()) {
    if (ids.size < 2) continue;
    const suffixes = new Set([...ids].map((id) => id.slice(-6)));
    for (const id of ids) {
      labels.set(id, suffixes.size === ids.size ? id.slice(-6) : id);
    }
  }
  return labels;
}

export function RecordLink({ item, field, children, onOpen, submissionLabel }) {
  const student = field === "student_name";
  if (!item || !onOpen || (!student && !materialNames.has(field)))
    return children;
  const id = student
    ? item.student_id
    : (item.submission_id ?? item.application_id);
  if (!id) return children;
  const links = item.links ?? item;
  return (
    <SafeLink
      type={student ? "portrait" : "submission"}
      url={student ? links.portrait_url : links.submission_url}
      expectedId={id}
      className="record-link"
      fallback={children}
      onOpen={onOpen}
    >
      {children}
      {submissionLabel && (
        <small className="submission-label">编号 {submissionLabel}</small>
      )}
    </SafeLink>
  );
}

export function FilterChips({ query, basis, names, onDrilldown }) {
  const filters = query?.filters ?? [];
  const period = rangeText(query?.time_range);
  const applicationLabels = applicationFilterLabels(query);
  if (!filters.length && !applicationLabels.length && !period && !basis)
    return null;
  return (
    <div className="filter-chips" aria-label="当前筛选条件">
      {period ? (
        <button
          type="button"
          className="filter-chip"
          onClick={() => onDrilldown({ clear_time_range: true })}
        >
          {period} <span aria-hidden="true">×</span>
        </button>
      ) : null}
      {filters.map((filter) => {
        const field = filter.field;
        const selected = Array.isArray(filter.value)
          ? filter.value
          : [filter.value];
        const label =
          field === "student_id" ? "学生" : labelFor(field, query.domain);
        const value =
          field === "student_id"
            ? selected.map((id) => names.get(id) || "指定学生").join("、")
            : filterValue(filter);
        const text = [
          "year",
          "degree",
          "publication_status",
          "review_status",
        ].includes(field)
          ? value
          : `${label}：${value}`;
        return (
          <button
            key={field}
            type="button"
            className="filter-chip"
            onClick={() => onDrilldown({ remove_filter: field })}
          >
            {text} <span aria-hidden="true">×</span>
          </button>
        );
      })}
      {applicationLabels.map((label) => (
        <span className="filter-chip" key={label}>
          {label}
        </span>
      ))}
      {basis ? <span className="basis-chip">{formatValue(basis)}</span> : null}
    </div>
  );
}

export function publicationFilter(query) {
  return query?.filters?.find(
    ({ field, operator }) =>
      field === "publication_status" && operator === "eq",
  )?.value;
}

export function CountLink({ action, people, label, drill, children }) {
  if (!action || !children) return children;
  const title =
    people || action.measure === "student_count"
      ? "查看学生名单"
      : "查看记录明细";
  return (
    <button
      type="button"
      className="count-link"
      title={title}
      aria-label={`${label}，${title}`}
      onClick={() => drill(action)}
    >
      {children}
    </button>
  );
}

export function MetricStrip({ metrics = [], status, onDrilldown }) {
  const visible = metrics.filter(({ value }) => value > 0);
  const cards = visible.filter(({ key, value }) => {
    if (!status || !["paper_record_count", "paper_student_count"].includes(key))
      return true;
    const specific = key.replace("paper_", `paper_${status}_`);
    return !visible.some(
      (metric) => metric.key === specific && metric.value === value,
    );
  });
  if (!visible.length) return null;
  return (
    <div className="kpi-strip">
      {cards.map((item) => (
        <button
          key={item.key ?? item.label}
          type="button"
          className="kpi"
          disabled={!item.drilldown_patch}
          title={
            item.drilldown_patch &&
            (item.unit === "人" ? "查看学生名单" : "查看记录明细")
          }
          onClick={() => onDrilldown(metricAction(item))}
        >
          <strong>
            {item.value}
            <small>{item.unit}</small>
          </strong>
          <span>{item.label}</span>
        </button>
      ))}
    </div>
  );
}

export function publicationBreakdown(result, query) {
  if (result.summary?.breakdown?.length) return result.summary.breakdown;
  if (query?.domain !== "paper" || query.operation !== "list") return [];

  const metrics = new Map(
    (result.summary?.metrics ?? []).map((metric) => [metric.key, metric]),
  );
  return Object.keys(publicationDates).flatMap((status) => {
    const recordMetric = metrics.get(`paper_${status}_record_count`);
    const studentMetric = metrics.get(`paper_${status}_student_count`);
    if (!recordMetric?.value || !studentMetric?.value) return [];
    return [
      {
        label: status,
        record_count: recordMetric.value,
        student_count: studentMetric.value,
        recordAction: metricAction(recordMetric),
        studentAction: metricAction(studentMetric),
      },
    ];
  });
}

function Breakdown({ rows, onDrilldown, unit }) {
  const visible = rows
    .filter((row) => row.record_count > 0)
    .map((row) => ({
      ...row,
      displayLabel: (row.label ?? "").split(" / ").map(formatValue).join(" / "),
    }));
  if (!visible.length) return null;
  return (
    <div className="breakdown">
      <div className="breakdown-bar" aria-hidden="true">
        {visible.map((row) => (
          <span
            key={row.label}
            className="breakdown-segment"
            style={{ flex: `${row.record_count} 1 0` }}
            title={`${row.displayLabel} ${row.record_count}${unit}`}
          />
        ))}
      </div>
      <div className="breakdown-pills" aria-label="查询结果分布">
        {visible.map((row) => {
          const records = row.recordAction ?? groupAction(row, "record_count");
          const students =
            row.studentAction ?? groupAction(row, "student_count");
          return (
            <span className="breakdown-pill group-counts" key={row.label}>
              <button
                type="button"
                disabled={!records}
                onClick={() => onDrilldown(records)}
              >
                {row.displayLabel} {row.record_count}
                {unit}
              </button>
              {" · "}
              <button
                type="button"
                disabled={!students}
                aria-label={`${row.displayLabel} ${row.student_count}人，查看学生名单`}
                onClick={() => onDrilldown(students)}
              >
                {row.student_count}人
              </button>
            </span>
          );
        })}
      </div>
    </div>
  );
}

function MaterialFields({ fields, item, onOpen }) {
  const visible = fields.filter(([, value]) => value != null && value !== "");
  if (!visible.length) return null;
  return (
    <dl className="paper-fields">
      {visible.map(([key, value]) => (
        <div key={key}>
          <dt>{labelFor(key)}</dt>
          <dd>
            <RecordLink item={item} field={key} onOpen={onOpen}>
              {formatValue(value)}
            </RecordLink>
          </dd>
        </div>
      ))}
    </dl>
  );
}

function PaperItem({
  item,
  submissionLabel,
  evidence,
  onOpen,
  scholarship,
  recordLabel,
}) {
  const isStudent = item.item_kind === "student_summary";
  const achievement = item.item_kind === "achievement_record";
  const dateField = scholarship
    ? "submitted_at"
    : achievement
      ? item.date_field
      : Object.hasOwn(publicationDates, item.publication_status)
        ? publicationDates[item.publication_status]
        : null;
  const date = isStudent
    ? item.latest_status_date
    : (item.fields?.[dateField] ?? item.status_date ?? item[dateField]);
  const dateLabel = labelFor(
    isStudent ? "latest_status_date" : (dateField ?? "status_date"),
  );
  const statusCounts = Object.entries(item.status_counts ?? {})
    .filter(([, count]) => count > 0)
    .map(
      ([status, count]) =>
        `${formatValue(status)} ${count}${scholarship ? "份" : "条"}`,
    );
  const fields = isStudent
    ? ["student_number", "year", "degree", "major", "direction", "stage"]
    : scholarship
      ? ["task_id", "task_title", "campaign_year", "total"]
      : [
          "submission_date",
          "acceptance_date",
          "publication_date",
          "journal",
          "doi",
          "contribution",
          "review_status",
          "review_actor_type",
          "archived_at",
        ];
  const details = achievement
    ? Object.entries(item.fields)
    : fields.map((field) => [field, item[field]]);
  if (submissionLabel) details.push(["submission_id", item.submission_id]);
  return (
    <article className="paper-item">
      <div className="paper-student">
        {item.student_name ? (
          <RecordLink item={item} field="student_name" onOpen={onOpen}>
            {item.student_name}
          </RecordLink>
        ) : (
          "未标注学生"
        )}
        {isStudent && item.student_number && (
          <small> {item.student_number}</small>
        )}
      </div>
      <div className="paper-title">
        <h5>
          {isStudent ? (
            `${item.matched_record_count} ${scholarship ? "份" : "条"}${recordLabel}`
          ) : (
            <RecordLink
              item={item}
              field="title"
              submissionLabel={submissionLabel}
              onOpen={onOpen}
            >
              {item.title ||
                item.task_title ||
                (scholarship
                  ? "奖学金申请"
                  : achievement
                    ? "未命名成果"
                    : "未命名论文")}
            </RecordLink>
          )}
        </h5>
        {item.version_number != null ? (
          <span className="paper-meta">
            提交版本 <span>V{item.version_number}</span>
          </span>
        ) : null}
      </div>
      <div className="paper-status">
        {isStudent ? (
          statusCounts.join(" · ") || "—"
        ) : (
          <span className="status-badge">
            {formatValue(
              item.application_status ??
                (achievement ? item.review_status : item.publication_status),
            )}
          </span>
        )}
      </div>
      <div className="paper-date">
        {date ? (
          <>
            <span className="paper-date-label">{dateLabel} </span>
            <time dateTime={date}>{formatDate(date)}</time>
          </>
        ) : (
          "—"
        )}
      </div>
      {evidence?.files?.length > 0 && <SourceFiles source={evidence} />}
      {item.applications?.length ||
      evidence?.field_pointers?.length ||
      details.some(([, value]) => value != null && value !== "") ? (
        <details>
          <summary>{isStudent ? "学生信息" : "材料字段"}</summary>
          {evidence?.field_pointers?.length ? (
            <SourceFields source={evidence} onOpen={onOpen} />
          ) : null}
          <MaterialFields
            fields={details.filter(
              ([key]) =>
                !evidence?.field_pointers?.some((field) => field.field === key),
            )}
            item={item}
            onOpen={onOpen}
          />
          {item.applications?.map((application) => (
            <p key={application.application_id}>
              <RecordLink item={application} field="title" onOpen={onOpen}>
                {application.title || application.task_title || "奖学金申请"}
              </RecordLink>{" "}
              · {formatValue(application.application_status)}
              {application.total != null
                ? ` · 核定总分 ${application.total}`
                : ""}
            </p>
          ))}
        </details>
      ) : null}
    </article>
  );
}

export function PaperTable({
  items,
  evidenceById,
  onOpen,
  domain = "paper",
  scholarship = domain === "scholarship",
}) {
  if (!items.length) return null;
  const labels = submissionLabels(items);
  const recordLabel = scholarship
    ? "奖学金申请"
    : domain === "paper"
      ? "论文记录"
      : `${formatValue(domain)}记录`;
  const achievement = items[0].item_kind === "achievement_record";
  const grouped = items[0].item_kind === "student_summary";
  return (
    <div className="paper-table">
      <div className="paper-table-head">
        <span className="paper-student">学生</span>
        <span className="paper-title">
          {grouped || scholarship
            ? recordLabel
            : achievement
              ? "成果名称"
              : "论文标题"}
        </span>
        <span className="paper-status">
          {achievement || scholarship || domain !== "paper"
            ? "审核状态"
            : "发表状态"}
        </span>
        <span className="paper-date">
          {scholarship && !grouped
            ? "提交日期"
            : achievement
              ? labelFor(items[0].date_field)
              : grouped
                ? "最近状态日期"
                : "状态日期"}
        </span>
      </div>
      {items.map((item, index) => (
        <PaperItem
          scholarship={scholarship}
          recordLabel={recordLabel}
          key={
            item.version_id ??
            `${item.submission_id ?? item.student_id}-${index}`
          }
          item={item}
          submissionLabel={labels.get(item.submission_id)}
          evidence={evidenceById?.get(item.version_id)}
          onOpen={onOpen}
        />
      ))}
    </div>
  );
}

export function Portrait({ portrait, sources, onOpen }) {
  const sourceById = new Map(
    sources.map((source) => [source.source_id, source]),
  );
  const records = (portrait.records ?? []).map((record) => {
    const source = sourceById.get(record.source_id);
    return {
      ...record,
      item_kind: "paper_record",
      student_name: portrait.student_name,
      student_id: portrait.student_id,
      links: {
        submission_url: source?.submission_url,
        portrait_url: portrait.portrait_url,
      },
    };
  });
  return (
    <div className="agent-portrait">
      <p>
        <RecordLink item={portrait} field="student_name" onOpen={onOpen}>
          {portrait.student_name}
        </RecordLink>
        {[portrait.year, portrait.degree, portrait.major, portrait.stage]
          .filter(Boolean)
          .map((value) => ` · ${value}`)}
      </p>
      {portrait.teachers?.length ? (
        <p>指导教师：{portrait.teachers.map(({ name }) => name).join("、")}</p>
      ) : null}
      <p>
        论文 {portrait.counts?.paper_records ?? 0} 条 · 年度报告{" "}
        {portrait.counts?.annual_records ?? 0} 条
      </p>
      {portrait.ability_assessment ? (
        <p>能力评价：{portrait.ability_assessment}</p>
      ) : null}
      {portrait.pending_snapshot_count > 0 ? (
        <p>待生成画像快照 {portrait.pending_snapshot_count} 条</p>
      ) : null}
      {portrait.notice ? <p>{portrait.notice}</p> : null}
      <PaperTable items={records} onOpen={onOpen} />
    </div>
  );
}

function SourceFiles({ source }) {
  return (
    <div className="paper-actions">
      {source.files?.map((file) => (
        <SafeLink
          key={file.file_id ?? file.download_url}
          type="file"
          url={file.download_url}
          expectedId={file.file_id}
        >
          {file.name || "下载附件"}
        </SafeLink>
      ))}
    </div>
  );
}

function SourceFields({ source, onOpen }) {
  const fields = source.field_pointers ?? [];
  const verification = [
    ...new Set(fields.map((field) => field.verification).filter(Boolean)),
  ];
  return (
    <div className="source-detail">
      {verification.length || source.archived_at ? (
        <p>
          {[
            ...verification.map(formatValue),
            source.archived_at ? `归档于${formatDate(source.archived_at)}` : "",
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
      ) : null}
      <MaterialFields
        item={source}
        onOpen={onOpen}
        fields={fields
          .filter(({ field }) => field !== "title")
          .map(({ field, value }) => [field, value])}
      />
    </div>
  );
}

function Evidence({ sources, notice, onOpen, inline = false }) {
  if (!sources.length)
    return notice ? <p className="data-as-of">{notice}</p> : null;
  const records = sources.map((source) => ({
    ...source,
    title: source.field_pointers?.find(({ field }) => field === "title")?.value,
  }));
  const labels = submissionLabels(records);
  const content = (
    <>
      {notice ? <p>{notice}</p> : null}
      {records.map((source) => (
        <div className="source-record" key={source.source_id}>
          <strong>
            <RecordLink
              item={source}
              field="title"
              submissionLabel={labels.get(source.submission_id)}
              onOpen={onOpen}
            >
              {source.title || labelFor(source.kind) || "材料依据"}
            </RecordLink>
            {source.version_number
              ? ` · 提交版本 V${source.version_number}`
              : ""}
          </strong>
          <SourceFields source={source} onOpen={onOpen} />
          <SourceFiles source={source} />
        </div>
      ))}
    </>
  );
  if (inline) return content;
  return (
    <details className="evidence-details">
      <summary>来源（{sources.length}）</summary>
      {content}
    </details>
  );
}

function SourceCounts({ summary, domain, onDrilldown }) {
  const keys =
    domain === "scholarship"
      ? ["application_count", "applicant_count"]
      : [`${domain}_record_count`, `${domain}_student_count`];
  const totals = summary.metrics?.filter(
    (metric) => keys.includes(metric.key) && !metric.group_key,
  );
  if (!totals?.length) return summary.headline && <p>{summary.headline}</p>;
  return (
    <div className="source-counts">
      {totals.map((metric) => (
        <span key={metric.key}>
          {metric.label}{" "}
          <CountLink
            action={metricAction(metric)}
            people={metric.unit === "人"}
            label={`${metric.label} ${metric.value}${metric.unit}`}
            drill={onDrilldown}
          >
            {metric.value}
          </CountLink>
          {metric.unit}
        </span>
      ))}
    </div>
  );
}

function singleStudentName(result) {
  const items = result.items ?? [];
  const student = items[0];
  if (
    !student?.student_name ||
    !validId(student.student_id) ||
    !items.every(
      ({ student_id, student_name }) =>
        student_id === student.student_id &&
        student_name === student.student_name,
    )
  ) {
    return "";
  }
  const count = result.summary?.metrics?.find(
    ({ key }) => key === "paper_student_count",
  )?.value;
  const page = result.pagination;
  const complete =
    page?.page === 1 && page.has_more === false && page.total === items.length;
  return count === 1 || (count == null && complete) ? student.student_name : "";
}

export function ResultCard({
  result,
  sourceNumber,
  query,
  userMessage,
  onDrilldown,
  onAction,
  onOpen,
}) {
  const specification = appliedQuery(result, query);
  const summary = result.summary ?? {};
  const items = (result.items ?? []).filter(({ item_kind }) =>
    [
      "paper_record",
      "student_summary",
      "achievement_record",
      "scholarship_record",
    ].includes(item_kind),
  );
  const portrait = result.portrait;
  const student = singleStudentName(result);
  const sources = result.sources ?? [];
  const compact =
    !!sourceNumber || (specification?.operation === "list" && items.length > 0);
  const evidenceById = new Map(
    sources.map((source) => [source.source_id, source]),
  );
  const shown = new Set(items.map((item) => item.version_id).filter(Boolean));
  const extraSources = sources.filter((source) => !shown.has(source.source_id));
  const names = new Map(
    [...items, ...(portrait ? [portrait] : [])]
      .filter((item) => item.student_name)
      .map((item) => [item.student_id, item.student_name]),
  );
  const achievement = [
    "software_copyright",
    "research_project",
    "competition",
    "exchange",
  ].includes(specification?.domain);
  const scholarship = specification?.domain === "scholarship";
  const heading = scholarship
    ? "奖学金申请"
    : achievement
      ? formatValue(specification.domain)
      : portrait
        ? `${portrait.student_name}的成长画像`
        : titleFromQuery(
            specification,
            specification?.domain === "paper"
              ? student
                ? `${student}的论文`
                : "论文查询"
              : "查询结果",
          );
  return (
    <section
      className="agent-result"
      id={runAnchor(result.query_run_id)}
      tabIndex={-1}
    >
      {!sourceNumber && (
        <>
          <h4>
            {heading}
            {achievement && specification.distinct_subject === "student"
              ? " · 学生名单"
              : ""}
          </h4>
          <FilterChips
            query={specification}
            basis={specification?.basis ?? summary.basis}
            names={names}
            onDrilldown={onDrilldown}
          />
        </>
      )}
      {summary.data_as_of ? (
        <p className="data-as-of">
          <time dateTime={summary.data_as_of}>
            截至 {calendarDate(summary.data_as_of)}
          </time>
        </p>
      ) : null}
      <Clarification
        prompt={result.clarification}
        userMessage={userMessage}
        onAction={onAction}
      />
      {compact ? (
        !portrait &&
        (!sourceNumber || (!items.length && !sources.length)) && (
          <SourceCounts
            summary={summary}
            domain={specification?.domain}
            onDrilldown={onDrilldown}
          />
        )
      ) : (
        <>
          {summary.headline ? <p>{summary.headline}</p> : null}
          <MetricStrip
            metrics={summary.metrics}
            status={publicationFilter(specification)}
            onDrilldown={onDrilldown}
          />
          <Breakdown
            rows={publicationBreakdown(result, specification)}
            unit={scholarship ? "份" : "条"}
            onDrilldown={onDrilldown}
          />
          <Evidence sources={sources} notice={summary.notice} onOpen={onOpen} />
        </>
      )}
      {!portrait || specification?.operation !== "portrait" ? (
        <PaperTable
          items={items}
          evidenceById={compact ? evidenceById : undefined}
          onOpen={onOpen}
          domain={specification?.domain}
        />
      ) : null}
      {compact && (
        <Evidence
          inline={!!sourceNumber}
          sources={extraSources}
          notice={summary.notice}
          onOpen={onOpen}
        />
      )}
      {!summary.headline && result.pagination?.total === 0 && !portrait ? (
        <p>没有符合条件的记录。</p>
      ) : null}
      {portrait ? (
        <Portrait portrait={portrait} sources={sources} onOpen={onOpen} />
      ) : null}
    </section>
  );
}

export function Clarification({
  prompt,
  userMessage = "",
  onAction,
  hideMessage = false,
}) {
  if (!prompt) return null;
  const suggestions = [...new Set(prompt.suggestions ?? [])];
  const candidates = (prompt.student_candidates ?? []).filter(
    (candidate) => validId(candidate.student_id) && candidate.student_name,
  );
  if (hideMessage && !suggestions.length && !candidates.length) return null;
  return (
    <div className="clarification">
      {!hideMessage && <p>{prompt.message}</p>}
      {suggestions.length || candidates.length ? (
        <div className="action-chips">
          {suggestions.map((suggestion) => (
            <button
              type="button"
              key={suggestion}
              onClick={() => onAction(suggestion)}
            >
              {suggestion}
            </button>
          ))}
          {candidates.map((candidate) => {
            const label = [
              candidate.student_name,
              candidate.year,
              candidate.degree,
              candidate.major,
            ]
              .filter(Boolean)
              .map(formatValue)
              .join(" · ");
            const query = prompt.selection_query;
            const action = query
              ? {
                  mode: "structured_spec",
                  spec: {
                    ...query,
                    filters: query.filters.map((filter) =>
                      filter.field === "student_id"
                        ? { ...filter, value: candidate.student_id }
                        : filter,
                    ),
                  },
                }
              : `${userMessage}（选定 student_id=${candidate.student_id}）`;
            return (
              <button
                type="button"
                key={candidate.student_id}
                onClick={() => onAction(action, `选择${label}`)}
              >
                {label}
              </button>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}

export function Pagination({ result, onDrilldown }) {
  const { page, has_more } = result.pagination ?? {};
  const pages = [];
  if (page > 1) pages.push(["上一页", page - 1]);
  if (has_more && page < 500) pages.push(["下一页", page + 1]);
  if (!pages.length) return null;
  return (
    <div className="follow-ups">
      {pages.map(([label, target]) => (
        <button
          type="button"
          key={label}
          onClick={() => onDrilldown(result.query_run_id, { page: target })}
        >
          {label}
        </button>
      ))}
    </div>
  );
}
