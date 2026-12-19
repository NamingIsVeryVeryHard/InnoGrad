import {
  achievementValue,
  PATENT_FIELDS,
  PATENT_FILE_ROLES,
  submissionLabel,
} from "../prototype/achievements-labels.js";

const fieldLabels = {
  ...PATENT_FIELDS,
  proof_attachment: "证明附件",
  patent_record_count: "专利申报记录数",
  patent_student_count: "专利申报学生数",
  papers: "论文成果",
  competitions: "竞赛成果",
  grade_stage: "培养阶段",
  research_application: "科研应用价值",
  student_service: "学生工作及社会服务",
  patent_preliminary: "初审专利",
  patent_application_only: "仅申请专利",
  software_count: "软著数量",
  task: "任务",
  task_id: "关联任务",
  task_title: "任务名称",
  period: "申报批次",
  keyword: "关键词",
  grade: "年级",
  campaign_year: "申报批次",
  submitted_at: "提交日期",
  total: "核定总分",
  title: "论文标题",
  publication_status: "发表状态",
  submission_date: "投稿日期",
  acceptance_date: "录用日期",
  publication_date: "发表日期",
  month: "月份",
  status_date: "状态日期",
  journal: "期刊 / 会议",
  doi: "DOI",
  article_url: "文章链接",
  external_article: "论文公开信息",
  paper_record_count: "论文申报记录数",
  published_paper_count: "已发表论文记录数",
  accepted_paper_count: "已录用论文记录数",
  submitted_paper_count: "已投稿论文记录数",
  authors: "作者列表",
  author_order: "本人作者顺序",
  author_identity: "本人身份",
  contribution: "本人贡献",
  competition_name: "竞赛名称",
  organizer: "主办方",
  award_level: "奖项",
  award_name: "奖学金名称",
  award_names: "申请奖项",
  application_status: "申请状态",
  reviewed_at: "审核日期",
  award_date: "获奖日期",
  team_members: "团队成员",
  team_size: "团队人数",
  my_role: "本人角色",
  proof_mode: "证明方式",
  publicity_url: "公示链接",
  description: "补充说明",
  activity_name: "会议或实践项目名称",
  activity_date: "活动日期",
  end_date: "结束日期",
  participation_mode: "参与方式",
  location_or_organizer: "主办单位 / 地点",
  presentation_title: "报告 / 海报题目",
  practice_task_description: "承担的具体实践任务",
  participation_summary: "参与说明",
  reference_url: "活动链接",
  review_status: "审核状态",
  review_actor_type: "审核方式",
  degree: "培养层次",
  major: "专业",
  direction: "研究方向",
  year: "年级",
  stage: "培养阶段",
  student_name: "学生",
  record_count: "记录数",
  student_count: "学生人数",
  student_id: "学生",
  student_number: "学号",
  version_number: "提交次数",
  archived_at: "归档日期",
  latest_status_date: "最近状态日期",
  matched_record_count: "符合条件的记录数",
  has_doi: "是否有 DOI",
  simulation: "模拟记录",
  verification: "核验状态",
  summary: "摘要",
  plan: "下一阶段计划",
  notice: "说明",
  software_name: "软件全称",
  version: "软件版本号",
  copyright_holders: "著作权人",
  development_work: "学生承担的开发工作",
  registration_status: "登记状态",
  registration_number: "登记号",
  registration_date: "登记日期",
  project_name: "项目或课题名称",
  project_number: "项目编号",
  approving_institution: "批准机构",
  project_start_date: "项目开始日期",
  project_end_date: "项目结束日期",
  student_role: "学生本人角色",
  role_description: "角色补充说明",
  stage_deliverables: "本阶段完成的具体事项",
  completion_date: "完成时间",
  linked_artifacts: "关联材料",
};

const enumLabels = {
  ...PATENT_FILE_ROLES,
  patent: "专利成果",
  list_patents: "查询专利",
  submitted: "已投稿",
  accepted: "已录用",
  published: "已发表",
  unregistered: "未登记",
  applying: "申请登记中",
  registered: "已登记",
  lead: "项目/子课题负责人",
  core_member: "核心成员",
  participant: "参与成员",
  other: "其他",
  experiment_report: "实验报告",
  dataset: "数据集",
  code: "代码",
  prototype: "原型",
  pending_review: "待审核",
  returned: "待补正",
  approved: "已通过",
  rejected: "未通过",
  archived: "已归档",
  current_effective_archives: "当前有效归档",
  submitted_latest: "最近一次提交",
  doctoral: "博士",
  master: "硕士",
  paper_record: "论文申报",
  student: "学生",
  aggregate: "统计",
  list: "明细",
  portrait: "学生画像",
  paper: "论文成果",
  annual: "年度报告",
  midterm: "中期考核",
  software_copyright: "软件著作权",
  research_project: "科研项目",
  competition: "竞赛与获奖",
  exchange: "学术交流",
  scholarship: "奖学金",
  attend: "参会",
  talk: "作报告",
  poster: "展示海报",
  practice_task: "承担具体实践任务",
  certificate_and_link: "证书附件 + 公示链接",
  certificate_only: "仅证书附件",
  link_only: "仅公示链接",
  first_author: "第一作者",
  co_first_author: "共同第一作者",
  corresponding_author: "通讯作者",
  other_author: "其他作者",
  human: "人工审核",
  agent: "智能审核",
  simulation: "模拟审核",
  human_approved_submission: "人工审核通过",
  agent_approved_submission: "智能审核通过",
  simulated_approved_submission: "模拟审核通过",
  submitted_unarchived_version: "已提交，尚未归档",
};

const titleLabels = {
  software_copyright: fieldLabels.software_name,
  research_project: fieldLabels.project_name,
  competition: fieldLabels.competition_name,
  exchange: fieldLabels.activity_name,
  scholarship: "申请标题",
};

const scholarshipLabels = {
  record_count: "申请份数",
  matched_record_count: "申请份数",
  student_count: "申请人数",
};

export function labelFor(value, domain) {
  if (domain === "scholarship" && Object.hasOwn(scholarshipLabels, value))
    return scholarshipLabels[value];
  if (domain === "patent" && Object.hasOwn(PATENT_FIELDS, value))
    return PATENT_FIELDS[value];
  if (value === "title" && domain)
    return titleLabels[domain] ?? fieldLabels.title;
  if (Object.hasOwn(fieldLabels, value)) return fieldLabels[value];
  return Object.hasOwn(enumLabels, value)
    ? enumLabels[value]
    : value
      ? "其他信息"
      : "";
}

export function applicationFilterLabels(query, items = []) {
  const labels = Object.entries(query?.application_filters ?? {}).map(
    ([field, value]) => {
      if (field === "task_id") {
        if (value == null) return "未关联任务";
        const task = items.find(
          (item) => item.task_id === value && item.task_title,
        );
        return task ? `任务：${task.task_title}` : "已指定任务";
      }
      return `${labelFor(field, "scholarship")}：${value === null ? "未填写" : resultValue(field, value)}`;
    },
  );
  if (query?.application_group)
    labels.push(`分组：${labelFor(query.application_group, "scholarship")}`);
  return labels;
}

export function resultValue(field, value) {
  if (field === "version_number") return submissionLabel(value);
  if (
    field.endsWith("_date") ||
    field.endsWith("_at") ||
    [
      "degree",
      "review_status",
      "application_status",
      "review_actor_type",
      "verification",
    ].includes(field)
  )
    return formatValue(value);
  return achievementValue(field, value, formatValue);
}

const diagnostic =
  /^\s*(?:工具调用|工具回执|工具返回|调用工具|tool_call|tool_result|Traceback|[A-Za-z]*(?:Error|Exception):|DEBUG\b)/i;
const protectedText =
  /(https?:\/\/[^\s，。；]+|10\.\d{4,9}\/[^\s，。；]+|《[^》]*》|“[^”]*”)/g;

export function assistantText(text) {
  if (!text) return "";
  if (diagnostic.test(text)) return "暂时无法显示回答，请重新提问。";
  if (/^r[1-9]\d*$/.test(text)) return "查询结果";
  if (/^[Vv][1-9]\d*$/.test(text)) return submissionLabel(text.slice(1));
  return text
    .split(protectedText)
    .map((part, index) => {
      if (index % 2) return part;
      return part
        .replace(
          /(?:(?:提交版本|提交记录|申报版本|材料版本|^版本)\s*[:：]?\s*[Vv]|version_number\s*[:：=]\s*)([1-9]\d*)(?![\w.-])/g,
          (_, number) => submissionLabel(number),
        )
        .replaceAll("最新提交版本", "最近一次提交")
        .replace(
          /(?:\bpatent_status\b|专利状态)\s*[：:=]\s*([a-z_]+)\b/g,
          (_, status) => "专利状态：" + resultValue("patent_status", status),
        )
        .replace(/(?:提交|任务|申报)编号[：:\s]+[a-zA-Z0-9-]+/g, "对应记录")
        .replace(
          /\b(student|task|submission|version|query_run|source|application)_id\s*[=:：]\s*[\w-]+/g,
          (_, kind) => {
            if (kind === "student") return "指定学生";
            if (kind === "task") return "指定任务";
            return "对应记录";
          },
        )
        .replace(/\b[a-z]+(?:_[a-z]+)+\b/g, (word) => {
          if (Object.hasOwn(fieldLabels, word)) return fieldLabels[word];
          if (word.endsWith("_id") || word.endsWith("_key")) return "关联记录";
          return Object.hasOwn(enumLabels, word) ? enumLabels[word] : word;
        });
    })
    .join("");
}

export function groupValue(row, key) {
  const value = row.group_key[key];
  if (key === "task_id") {
    if (value == null) return "未关联任务";
    return row.label && row.label !== value ? row.label : "未命名任务";
  }
  if (key.endsWith("_id")) return "已选记录";
  return resultValue(key, value);
}

const shanghaiDate = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Shanghai",
});

export function calendarDate(value) {
  if (!value) return "";
  if (/^\d{4}-\d{1,2}-\d{1,2}$/.test(value)) return value;
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? String(value)
    : shanghaiDate.format(date);
}

export function formatDate(value) {
  return calendarDate(value).replace(
    /^(\d{4})-(\d{1,2})-(\d{1,2})$/,
    (_, year, month, day) => `${year}年${Number(month)}月${Number(day)}日`,
  );
}

export function formatValue(value) {
  if (value == null || value === "") return "—";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "string") {
    if (/^\d{4}-\d{2}-\d{2}/.test(value)) return formatDate(value);
    return Object.hasOwn(enumLabels, value) ? enumLabels[value] : value;
  }
  if (Array.isArray(value)) {
    if (!value.length) return "—";
    return value
      .map((item) => {
        if (item && typeof item === "object" && "name" in item) {
          const prefix = item.order ? `${item.order}. ` : "";
          const selfTag = item.is_self ? "（本人）" : "";
          return `${prefix}${item.name}${selfTag}`;
        }
        if (item && typeof item === "object" && "title" in item)
          return item.title;
        return formatValue(item);
      })
      .join("、");
  }
  if (typeof value === "object")
    return Object.entries(value)
      .map(
        ([key, part]) =>
          (fieldLabels[key] || "其他信息") + "：" + formatValue(part),
      )
      .join("、");
  return String(value);
}

export { enumLabels, fieldLabels };

const reviewLabels = {
  ...fieldLabels,
  PATENT_LOCAL_STUDENT_NAME: "发明人姓名与本人排序",
  PAPER_LOCAL_STUDENT_NAME: "作者姓名与本人排序",
  patent_title: "专利名称",
  PAPER_LOCAL_DOI: "DOI",
  PAPER_LOCAL_AUTHOR_ORDER: "本人作者顺序",
  OCR_TEXT_EXTRACTION: "附件文字识别",
  ORIGINAL_VERIFICATION: "原件核验",
  SEMANTIC_REVIEW: "材料内容核对",
  ATTACHMENT_READABILITY: "附件可读性",
  MATERIAL_EVIDENCE: "证明材料",
  FORM_COMPLETENESS: "必填信息",
  paper_title: "论文标题",
  authors_order: "作者顺序",
  doi_and_article_url: "DOI 与文章链接",
  publication_date_recorded: "发表日期",
  doi_and_url: "DOI 与文章链接",
  title_consistency: "论文标题",
  author_order_and_identity: "作者顺序与身份",
  journal_and_doi: "期刊与 DOI",
  contribution_statement: "本人贡献声明",
  external_article_metadata: "论文公开信息",
  software_copyright_name: "软件全称",
  is_self: "本人",
};

export function reviewText(text) {
  if (
    diagnostic.test(text) ||
    /^(?:模型服务拒绝请求|模型返回内容无法解析|模型未返回有效|审核响应缺少必需字段|审核服务返回了无效|无法连接模型服务|等待模型服务响应超时|后台审核执行异常)/.test(
      text,
    )
  )
    return "自动审核未完成，请稍后重试。";
  if (text === "当前为规则初审，未调用语言模型")
    return "本次仅按审核规则检查材料。";
  if (text === "模型未提供完整可核验的原文证据，该项降级为无法判断")
    return "缺少可核验的原文依据，暂时无法判断。";
  if (
    String(text).startsWith("Agent 审核通过：材料检查完整，证据可追溯。报告 ")
  )
    return "材料检查完整，审核依据可查。";
  return assistantText(String(text || ""))
    .replace(/^Agent 材料审核退回补正[^\n]*\n/, "")
    .replace(/^Agent 审核通过/, "审核通过")
    .replace(/^Agent 材料审核通过/, "材料审核通过")
    .replace(/\s*报告\s*[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}。?$/i, "")
    .replaceAll("Agent 审核详情", "审核详情")
    .replace(
      /^(\[(?:不符合|无法判断|存在限制)\])\s+([A-Za-z][\w.-]*)(?=[：:（；]|$)/gm,
      (_, label, rule) => label + " " + reviewName(rule),
    )
    .split(protectedText)
    .map((part, index) => {
      if (index % 2) return part;
      return part
        .replace(
          /(?:原文行号|原文|来源|证据|原件)?\s*[(（]?\bS\d+(?:\s*[-–—、,，]\s*S?\d+)*\b[)）]?/g,
          "原文",
        )
        .replace(/\breferences\b/g, "已关联成果")
        .replace(/\b[A-Za-z][A-Za-z0-9_]*\b/g, (word) => {
          if (Object.hasOwn(reviewLabels, word)) return reviewLabels[word];
          if (/^(PAPER_LOCAL_|ANNUAL_REF_)/.test(word)) return reviewName(word);
          return Object.hasOwn(enumLabels, word) ? enumLabels[word] : word;
        });
    })
    .join("");
}

export const reviewConclusions = {
  compliant: "符合",
  non_compliant: "不符合",
  unable_to_determine: "无法判断",
  not_applicable: "不适用",
};

export function reviewName(id) {
  if (id === "PAPER_LOCAL_STUDENT_NAME") return "本人作者顺位";
  if (id === "PATENT_LOCAL_STUDENT_NAME") return "本人发明人顺位";
  if (String(id).startsWith("ANNUAL_REF_UNREGISTERED_")) return "成果关联提醒";
  if (Object.hasOwn(reviewLabels, id)) return reviewLabels[id];
  const patentField = /^patent_(.+)$/i.exec(id)?.[1].toLowerCase();
  if (Object.hasOwn(PATENT_FIELDS, patentField))
    return PATENT_FIELDS[patentField];
  if (String(id).startsWith("ANNUAL_REF_")) return "年度报告引用材料";
  if (/^PAPER_LOCAL_DOI_/.test(id)) return "DOI";
  const field = String(id)
    .toLowerCase()
    .replace(
      /^(paper|software_copyright|research_project|exchange|competition)_/,
      "",
    );
  return Object.hasOwn(reviewLabels, field) ? reviewLabels[field] : "材料核对";
}

export function reviewOpinion(decision) {
  if (decision.actor_type !== "agent") return decision.opinion;
  return reviewText(decision.opinion);
}

export const jobLabels = {
  queued: "排队中",
  running: "审核中",
  succeeded: "审核已完成",
  failed: "审核失败",
  cancelled: "已取消",
};
