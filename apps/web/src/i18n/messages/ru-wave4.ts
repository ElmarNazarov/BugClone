import type { enWave4 } from "@/i18n/messages/en-wave4";

/** Russian strings for the wave-4 screens (same keys as `enWave4`). */
export const ruWave4: Record<keyof typeof enWave4, string> = {
  // ------------------------------------------------------------------ run resume (WAITING_INPUT)
  "run.resume": "Продолжить запуск",
  "run.resumeHelp": "Запуск остановлен, потому что не хватает входных данных. Добавьте их (приложите материалы или измените кейс) и продолжите: воркер продолжит с места остановки.",
  "run.resumeReason": "Что было добавлено",
  "run.resumeReasonHelp": "Необязательно. Записывается в журнал аудита после маскирования; не более {max} символов.",
  "run.resumeReasonTooLong": "Не более {max} символов.",
  "run.resumeRequested": "Продолжение запрошено. Запуск продолжится, когда его возьмёт воркер.",
  "run.resuming": "Продолжение…",
};
