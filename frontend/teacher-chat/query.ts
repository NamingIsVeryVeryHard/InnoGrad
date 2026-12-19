import { z } from "zod";

// Only project fields used by the chat controls. Preserve the domain-specific
// columns and answer bindings for the existing result renderers.
const selection = z
  .object({
    operation: z.enum(["aggregate", "list", "portrait"]),
    basis: z.string().optional(),
    time_range: z
      .object({ field: z.string(), from: z.string(), to: z.string() })
      .nullish(),
    filters: z
      .array(
        z.object({
          field: z.string(),
          operator: z.string().default("eq"),
          value: z
            .union([z.string(), z.boolean(), z.number(), z.array(z.string())])
            .nullable(),
        }),
      )
      .default([]),
  })
  .passthrough();

export const querySpec = z.discriminatedUnion("domain", [
  selection.extend({
    domain: z.literal("paper"),
    distinct_subject: z
      .enum(["paper_record", "student", "roster", "unmatched_students"])
      .optional(),
  }),
  selection.extend({
    domain: z.literal("scholarship"),
    distinct_subject: z
      .enum(["application", "applicant", "award_application"])
      .optional(),
    application_filters: z.record(z.string().nullable()).optional(),
    application_group: z.string().nullish(),
  }),
  selection.extend({
    domain: z.enum([
      "patent",
      "software_copyright",
      "research_project",
      "competition",
      "exchange",
    ]),
    distinct_subject: z.enum(["achievement_record", "student"]).optional(),
  }),
]);

const metric = z
  .object({
    key: z.string(),
    label: z.string(),
    value: z.number(),
    unit: z.string(),
    drilldown_patch: z.record(z.unknown()).nullish(),
  })
  .passthrough();
const breakdown = z
  .object({
    group_key: z.record(z.string().nullable()),
    label: z.string(),
    record_count: z.number(),
    student_count: z.number(),
    drilldown_patch: z.record(z.unknown()).nullish(),
  })
  .passthrough();

export const resultEnvelope = z
  .object({
    schema_version: z.literal("teacher-agent-result-1").optional(),
    status: z.literal("ok").optional(),
    query_run_id: z.string().min(1),
    applied_query: querySpec,
    summary: z
      .object({
        headline: z.string().nullish(),
        metrics: z.array(metric).default([]),
        breakdown: z.array(breakdown).default([]),
      })
      .passthrough(),
    items: z
      .array(
        z
          .object({
            item_kind: z.enum([
              "paper_record",
              "student_summary",
              "scholarship_record",
              "achievement_record",
            ]),
            student_id: z.string(),
            student_name: z.string(),
          })
          .passthrough(),
      )
      .default([]),
    pagination: z
      .object({ page: z.number().int().positive(), has_more: z.boolean() })
      .passthrough()
      .nullish(),
  })
  .passthrough();

export type QuerySpec = z.infer<typeof querySpec>;
export type ResultEnvelope = z.infer<typeof resultEnvelope>;
export type SurfaceAction =
  | { metric: string }
  | {
      group_key: Record<string, string | null>;
      measure: "record_count" | "student_count";
    }
  | { page: number }
  | { remove_filter: string }
  | { clear_time_range: true };

export type TeacherApi = (
  path: string,
  options: RequestInit,
) => Promise<unknown>;

export async function drillResult(
  api: TeacherApi,
  runId: string,
  action: SurfaceAction,
  region: "main" | "detail" | "inline",
  signal: AbortSignal,
) {
  const response = await api(
    `/teacher-agent/runs/${encodeURIComponent(runId)}/drilldown?region=${region}`,
    { method: "POST", body: JSON.stringify(action), signal },
  );
  return z
    .object({
      target: z.enum(["main", "detail"]).optional(),
      result: resultEnvelope,
    })
    .passthrough()
    .parse(response);
}
