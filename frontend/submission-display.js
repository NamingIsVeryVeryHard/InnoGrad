import { submissionLabel } from "./prototype/achievements-labels.js";
import {
  assistantText,
  enumLabels,
  fieldLabels,
  labelFor,
  resultValue,
  formatValue,
  reviewText,
} from "./teacher-chat/field-labels.js";

export function displayLabel(labels, code, fallback) {
  return Object.hasOwn(labels, code) ? labels[code] : fallback;
}

export { submissionLabel };

export function evidencePlace(evidence) {
  if (/^[1-9]\d*$/.test(evidence.page_number))
    return `第 ${evidence.page_number} 页`;
  const paragraph = /^(?:p-)?([1-9]\d*)$/.exec(evidence.paragraph_id);
  return paragraph ? `第 ${paragraph[1]} 段` : "";
}

const formLabels = {
  ...fieldLabels,
  summary: "总结",
  is_team: "团队参赛",
  period: "所属学年",
};

const choiceFields = new Set([
  "publication_status",
  "participation_mode",
  "author_identity",
  "proof_mode",
  "registration_status",
  "student_role",
  "review_status",
  "review_actor_type",
  "verification",
]);

export function materialField(field, value, kind) {
  if (
    !Object.hasOwn(formLabels, field) ||
    /_(id|key)$/.test(field) ||
    value == null ||
    value === ""
  )
    return null;
  if (kind === "patent")
    return [labelFor(field, kind), resultValue(field, value)];
  let label = formLabels[field];
  if (field === "title" && kind !== "paper") label = "材料标题";
  if (field === "summary" && kind === "annual") label = "本学年进展与总结";
  if (field === "version_number") return ["提交记录", submissionLabel(value)];
  if (choiceFields.has(field))
    return [label, displayLabel(enumLabels, value, "待确认")];
  if (field === "external_article" && typeof value === "object") {
    const parts = ["title", "authors", "doi", "article_url"]
      .map((key) => materialField(key, value[key], "paper"))
      .filter(Boolean)
      .map((entry) => entry.join("："));
    return parts.length ? [label, parts.join("、")] : null;
  }
  return [label, typeof value === "string" ? value : formatValue(value)];
}

export function checkText(text) {
  if (!text) return "";
  if (String(text).includes("包含未定义字段"))
    return "表单中有无法识别的内容，请刷新页面后核对并重新提交。";
  if (/^[a-z][a-z0-9]*_[a-z0-9_]+$/i.test(text))
    return displayLabel(formLabels, text, "请核对材料。");
  const missing = /^缺少(?:字段|必填信息)：(.+)$/.exec(text);
  if (missing) {
    const fields = missing[1]
      .split(/[,、]/)
      .map((key) => displayLabel(formLabels, key.trim(), "必填信息"));
    return "请核对并补全" + [...new Set(fields)].join("、");
  }
  if (text === "当前为规则初审，未调用语言模型")
    return "本次仅按审核规则检查材料。";
  return reviewText(assistantText(String(text)));
}
