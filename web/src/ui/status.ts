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
