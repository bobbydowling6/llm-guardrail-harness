import { z } from "zod";

export const ResponseStatusSchema = z.enum(["answered", "refused", "fallback"]);

export const CitationSchema = z.object({
  source_id: z.string().min(1).max(128),
  title: z.string().min(1).max(256),
  snippet: z.string().min(1).max(1000),
  score: z.number().min(0).max(1),
});

export const QAResponseSchema = z
  .object({
    status: ResponseStatusSchema,
    answer: z.string().min(1).max(4000),
    citations: z.array(CitationSchema),
    confidence: z.number().min(0).max(1),
    prompt_version: z.string().min(1).max(64),
    latency_ms: z.number().int().nonnegative(),
    guardrail_flags: z.array(z.string()).default([]),
  })
  .superRefine((data, ctx) => {
    if (data.status === "refused" && data.citations.length > 0) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["citations"],
        message: "Refused responses must not contain citations.",
      });
    }
    if (data.status === "answered" && data.citations.length === 0) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["citations"],
        message: "Answered responses must include at least one citation.",
      });
    }
  });

export type Citation = z.infer<typeof CitationSchema>;
export type QAResponse = z.infer<typeof QAResponseSchema>;

export function parseQAResponse(payload: unknown): QAResponse {
  return QAResponseSchema.parse(payload);
}