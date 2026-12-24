import type { SiteReach } from "./api/types";
import { fmtDate } from "./ui/kit";

/* Дойдет ли правка до сайта клиента (Issue #1584, docs/SITE-REPO.md, раздел 3б). Видит команда Echo AI. */

const OURS = "Что делать с выкладкой, решает команда Echo AI через выданный доступ, клиента ни о чем не просим.";
const DAILY = "Проверяем снова раз в сутки.";
export const REACH_EDITS_STOPPED = `Правки остановлены: файлы в репозитории меняются, а сайт показывает прежние страницы. ${OURS} ${DAILY} Вернуть прежний текст можно и сейчас.`;
export const REACH_MERGES_STOPPED = `Объединение остановлено: файлы страниц удаляются, а сайт их все еще открывает. ${OURS} ${DAILY} Вернуть убранные страницы можно и сейчас.`;

/** Что сказать сотруднику у правки (edits) или у объединения (merges) страниц. Все хорошо или проверки не было: пусто. */
export function reachNotes(r: SiteReach | null | undefined, what: "edits" | "merges"): string[] {
  if (!r) return [];
  const out: string[] = [];
  if (what === "merges" && r.merges === "stopped") out.push(REACH_MERGES_STOPPED);
  if (what === "edits") {
    if (r.edits === "stopped") out.push(REACH_EDITS_STOPPED);
    if (r.edits === "one") out.push("Меняет ли выкладка сайта уже вышедшие страницы, пока не знаем. Из списка ссылок уйдет одна, остальные пойдут, когда она появится на сайте.");
    if (r.missing && r.pages !== null) out.push(`Без исходника в основной ветке: ${r.missing} из ${r.pages} страниц раздела статей. Через репозиторий их не поправить.`);
    if (r.match === "no" || r.match === "part") out.push(`${r.match === "no" ? "Проверенные страницы сайта не совпадают" : "Часть проверенных страниц сайта не совпадает"} с файлами в репозитории. Правку такой страницы мы не примем.`);
  }
  if (out.length && r.checked_at) out.push(`Проверено ${fmtDate(r.checked_at)}.`);
  return out;
}
