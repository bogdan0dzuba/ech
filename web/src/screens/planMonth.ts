import type { PlanStage, StrategyPlanItem, StrategyPlanView } from "../api/types";

/** Путь темы: тема, статья, публикация. */
export const PATH_STEPS = ["Тема", "Статья", "Публикация"] as const;
export type PathState = "done" | "now" | "todo";

/** Где тема на пути, простыми словами. Состояние статьи не выдумываем: ровно то, что сообщил сервер. */
export const STAGE: Record<PlanStage, { text: string; path: [PathState, PathState, PathState] }> = {
  topic: { text: "Тема ждет согласования плана", path: ["now", "todo", "todo"] },
  queued: { text: "Тема согласована, статью подготовим", path: ["done", "todo", "todo"] },
  preparing: { text: "Статья в подготовке", path: ["done", "now", "todo"] },
  review: { text: "Статья готова, ее можно прочитать в «Статьях»", path: ["done", "now", "todo"] },
  revision: { text: "Вы попросили правки, статью дорабатывают", path: ["done", "now", "todo"] },
  approved: { text: "Статья утверждена и ждет публикации", path: ["done", "done", "now"] },
  awaiting: { text: "Публикация отправлена, ждем выхода страницы на сайте", path: ["done", "done", "now"] },
  problem: { text: "Публикация не удалась или идет дольше обычного", path: ["done", "done", "now"] },
  published: { text: "Страница опубликована", path: ["done", "done", "done"] },
  rejected: { text: "Вы отклонили статью", path: ["done", "now", "todo"] },
  withdrawn: { text: "Статья снята и ждет новой версии", path: ["done", "now", "todo"] },
  page_update: { text: "Обновление страницы сайта: новая статья не пишется", path: ["done", "todo", "todo"] },
};

/** Темп графика словами: «по одной статье в день» или «около одной статьи в N дн.». Нет чисел: пусто. */
export function paceText(perMonth: number | null, windowDays: number | null): string {
  if (!perMonth || !windowDays || perMonth < 1) return "";
  const step = windowDays / perMonth;
  if (step >= 0.9 && step <= 1.1) return "по одной статье в день";
  if (step < 0.9) return `${perMonth} статей в месяц, в среднем больше одной в день`;
  return `около одной статьи в ${Math.round(step)} дн.`;
}

/** Пояснение к плановым датам. Только то, что известно: от чего считаем, сколько статей, что дата ориентир. */
export function scheduleText(s: StrategyPlanView["schedule"], fmt: (iso: string | null) => string): string {
  if (s.status !== "ok" || !s.from) return "Плановые даты пока не рассчитаны: нет плана или числа статей в месяц.";
  const pace = paceText(s.per_month, s.window_days);
  const lead = s.lead_days ? `${s.lead_days} дн. на подготовку и утверждение статьи` : "время на подготовку и утверждение";
  const base =
    s.basis === "approved"
      ? `Плановые даты считаем от согласования плана плюс ${lead}: первая ${fmt(s.from)}, дальше ${pace}.`
      : `Даты ориентировочные: так будет, если согласовать план сегодня (${lead}, первая ${fmt(s.from)}, дальше ${pace}). После согласования даты считаются от дня согласования.`;
  return `${base} Плановая дата это ориентир, а не обещание: точная дата появляется, когда статью подготовят.`;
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
  i.stage === "review" && i.needs_client ? "Статья готова и ждет вашего решения в «Статьях»" : STAGE[i.stage].text;

export const NOTE_MAX = 1000;
