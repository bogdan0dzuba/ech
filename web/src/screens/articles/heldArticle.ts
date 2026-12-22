import type { ArticleSummary } from "../../api/types";
import { fmtDate } from "../../ui/kit";
import { articleBadge, AUTO_ACCEPT_BADGE } from "../../ui/status";

/** До старта и во время паузы показываем сохраненное состояние без призыва к действию и прогноза выхода. */
export function heldArticle(a: ArticleSummary) {
  const badge = a.auto_accept ? AUTO_ACCEPT_BADGE
    : a.status === "in_review" ? { label: "На согласовании", tone: undefined }
    : a.status === "scheduled" ? { label: "Запланирована ранее", tone: undefined }
    : articleBadge(a.status, null);
  return {
    badge,
    caption: `Обновлена: ${fmtDate(a.updated_at)}`,
  };
}
