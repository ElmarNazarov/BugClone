/**
 * English strings for the wave-4 screens (run resume, capsule signing key, finding hand-off, case
 * approval filters, typed fault profiles and experiment arms, evidence conflicts with resolution,
 * the visual-timeline laboratory). Merged into `en`; `ruWave4` is typed against these keys, so a
 * missing Russian translation is a compile error.
 */
export const enWave4 = {
  // ------------------------------------------------------------------ run resume (WAITING_INPUT)
  "run.resume": "Resume run",
  "run.resumeHelp": "The run stopped because an input is missing. Supply it (attach the evidence or edit the case), then resume: the worker continues where the run stopped.",
  "run.resumeReason": "What was supplied",
  "run.resumeReasonHelp": "Optional. Recorded in the audit log after redaction; at most {max} characters.",
  "run.resumeReasonTooLong": "Use at most {max} characters.",
  "run.resumeRequested": "Resume requested. The run continues when the worker picks it up.",
  "run.resuming": "Resuming…",
} as const;
