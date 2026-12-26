import type { PlanStage, StrategyPlanItem, StrategyPlanView } from "../api/types";

/** Где тема на пути, простыми словами. Состояние статьи не выдумываем: ровно то, что сообщил сервер. */
export const STAGE: Record<PlanStage, string> = {
  topic: "Тема ждет согласования плана",
  queued: "Тема согласована, статью подготовим",
  preparing: "Статья в подготовке",
  review: "Статья готова",
  revision: "Вы попросили правки, статью дорабатывают",
  approved: "Статья утверждена и ждет публикации",
  awaiting: "Публикация отправлена, ждем выхода страницы на сайте",
  problem: "Публикация не удалась или идет дольше обычного",
  published: "Страница опубликована",
  rejected: "Вы отклонили статью",
  withdrawn: "Статья снята и ждет новой версии",
  page_update: "Обновление страницы сайта: новая статья не пишется",
};

/** Пояснение к датам, пока план не согласован. После согласования строка сама говорит «по графику». */
export function scheduleText(s: StrategyPlanView["schedule"]): string {
  if (s.status !== "ok" || !s.from) return "Плановые даты пока не рассчитаны: нет плана или числа статей в месяц.";
  return s.basis === "approved" ? "" : "Даты ориентировочные: так будет, если согласовать план сегодня.";
}

/** Подпись к дате темы. */
export function dateCaption(i: StrategyPlanItem): string {
  if (i.date_kind === "published") return "вышла";
  if (i.date_kind === "article") return "дата статьи";
  if (i.date_kind === "plan") return i.late ? "по графику срок прошел" : "по графику";
  return "";
}

/** Что с темой сейчас. Готовая статья либо выйдет сама, либо ждет решения клиента: это говорит сервер. */
export const stageText = (i: Pick<StrategyPlanItem, "stage" | "needs_client">): string =>
  i.stage === "review" && i.needs_client ? "Статья готова и ждет вашего решения" : STAGE[i.stage];

export const NOTE_MAX = 1000;
