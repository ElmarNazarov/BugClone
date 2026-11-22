import type { enWorkflows } from "@/i18n/messages/en-workflows";

/** Russian strings for the wave-3 workflows (same keys as `enWorkflows`). */
export const ruWorkflows: Record<keyof typeof enWorkflows, string> = {
  // ------------------------------------------------------------------ errors / blocked states
  "error.unsupported": "Такая конфигурация не поддерживается.",
  "error.dependencyMismatch": "Обязательная зависимость не совпадает.",
  "blocked.title": "Заблокировано",
  "blocked.remediation": "Как исправить",
  // ------------------------------------------ downloads / audit export
  "download.started": "Загрузка началась. Подписанная ссылка действует до {time}.",
  "auditExport.status.QUEUED": "В очереди",
  "auditExport.status.RUNNING": "Выполняется",
  "auditExport.status.COMPLETED": "Готово",
  "auditExport.status.FAILED": "Ошибка",
  "auditExport.events": "События",
  "auditExport.chain": "Цепочка хешей",
  "auditExport.chainVerified": "Проверена",
  "auditExport.chainBroken": "Не проверена",
  "auditExport.head": "Хеш вершины",
};
