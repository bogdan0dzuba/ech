import type { ArticleStatus, ConnectionStatus } from "../api/types";
import type { Tone } from "./kit";

export const CONNECTION_STATUS: Record<ConnectionStatus, { label: string; tone?: Tone }> = {
  not_connected: { label: "Не подключено" },
  connected: { label: "Подключено", tone: "ok" },
  action_required: { label: "Нужно действие", tone: "warn" },
  error: { label: "Ошибка подключения", tone: "crit" },
  revoked: { label: "Отозвано" },
};

export const ARTICLE_STATUS: Record<ArticleStatus, { label: string; tone?: Tone }> = {
  draft: { label: "Черновик" },
  in_review: { label: "Ждет вашего решения", tone: "warn" },
  approved: { label: "Утверждена", tone: "ok" },
  scheduled: { label: "В расписании", tone: "accent" },
  published: { label: "Опубликована", tone: "ok" },
  revision_requested: { label: "Отправлена на правки", tone: "accent" },
  rejected: { label: "Отклонена" },
  failed: { label: "Не удалось опубликовать", tone: "crit" },
  withdrawn: { label: "Снята, ждет нового импорта", tone: "warn" },
};

/**
 * Честная подпись даты статьи (A-UI-01, Issue 379): «Выйдет» только для утвержденной
 * и запланированной статьи; для остальных дата плановая, у отклоненной даты нет.
 * Возвращает null, если подписывать нечем (тогда показывают «Обновлена»).
 */
export function articleDateCaption(status: ArticleStatus, publishAt: string | null, fmt: (iso: string) => string): string | null {
  if (!publishAt || status === "rejected") return null;
  if (status === "published") return `Опубликована: ${fmt(publishAt)}`;
  if (status === "approved" || status === "scheduled") return `Выйдет: ${fmt(publishAt)}`;
  return `План: ${fmt(publishAt)}`;
}
