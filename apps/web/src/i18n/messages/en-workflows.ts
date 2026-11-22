/**
 * English strings for the wave-3 workflows (project lists, experiments, fix proposals,
 * integrations, adapter trust, visual laboratory, onboarding). Merged into `en`; the Russian
 * counterpart is typed against these keys, so a missing translation is a compile error.
 */
export const enWorkflows = {
  // ------------------------------------------------------------------ errors / blocked states
  "error.unsupported": "This configuration is not supported.",
  "error.dependencyMismatch": "A required dependency does not match.",
  "blocked.title": "Blocked",
  "blocked.remediation": "How to fix",
  // ------------------------------------------ downloads / audit export
  "download.started": "Download started. The signed link expires at {time}.",
  "auditExport.status.QUEUED": "Queued",
  "auditExport.status.RUNNING": "Running",
  "auditExport.status.COMPLETED": "Completed",
  "auditExport.status.FAILED": "Failed",
  "auditExport.events": "Events",
  "auditExport.chain": "Hash chain",
  "auditExport.chainVerified": "Verified",
  "auditExport.chainBroken": "Not verified",
  "auditExport.head": "Head hash",
} as const;
