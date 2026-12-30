// Запрет отправки после простоя или восстановления базы: тексты блока «Отправка остановлена» (Issue #2126).
// Решает сервер (app/echo_api/publishing/restore_guard.py), здесь только слова.
import { ApiRequestError, type ImportSource, type PublisherGuard } from "../api/types";
import { errorText } from "../errors";
import { REAUTH_TEXT } from "./totpModel";

const REPO = "https://github.com/bogdan0dzuba/ech";
export const GUIDE_URL = `${REPO}/blob/main/docs/BACKUP.md#публикатор-после-восстановления-issue-373-решение-86`;

/** Простой: запись о публикаторе цела, он только долго не запускался. Остальные причины значат другую базу. */
export const isGap = (g: PublisherGuard) => g.hold_reason === "run_gap";

const REASON: Record<string, string> = {
  run_gap: "Публикатор не запускался больше часа или часы сервера сбились. Чаще всего сервер стоял или публикатор выключали.",
  db_identity_changed: "Базу восстановили из копии или перенесли.",
  guard_missing: "В базе не было записи о публикаторе: похоже, ее восстановили из старой копии.",
  manual: "Запрет включил сотрудник.",
};
export const reasonText = (reason: string) => REASON[reason] ?? "Причина этой версии кабинета неизвестна: обновите страницу.";

export const NOT_READY = "В базе нет записи о публикаторе. Кнопка снятия появится, когда запрет включит его ближайший запуск или команда restore-hold из инструкции.";

/** Чем повторить загрузку статей. Порядок и условия: docs/BACKUP.md, «Повторный импорт до снятия запрета». */
export const IMPORTS: Record<ImportSource, { name: string; how: string; url: string; link: string }> = {
  release: { name: "Статьи Echo AI", how: "действие import-content", url: `${REPO}/actions/workflows/launch-api.yml`, link: "«Запуск API»" },
  ext: { name: "Статьи клиентов", how: "с отметкой reimport", url: `${REPO}/actions/workflows/content-deliver.yml`, link: "«Доставка статей из закрытого репозитория»" },
};

export const CONFIRM_GAP = "Это был простой: базу из копии не восстанавливали, сервер к снимку не откатывали";
export const CONFIRM_RESTORED = "Весь список из инструкции пройден";
export const confirmText = (g: PublisherGuard) => (isGap(g) ? CONFIRM_GAP : CONFIRM_RESTORED);

export const NOTE_MIN = 10;
export const NOTE_MAX = 300;
/** Как на сервере (restore_guard._visible): пробелы и невидимые знаки не считаются. */
export const visibleLength = (note: string) => [...note].filter((ch) => !/[\s\p{C}]/u.test(ch)).length;

export const NOTE_SHORT = `Запишите, что проверено: не меньше ${NOTE_MIN} знаков.`;
const NOT_CONFIRMED = "Поставьте отметку: без нее запрет не снимается.";
export const CHANGED = "Пока страница была открыта, запрет включили заново. Проверьте причину и время, затем повторите.";

/** Чего не хватает в форме, или null. */
export function formError(note: string, confirmed: boolean): string | null {
  if (visibleLength(note) < NOTE_MIN) return NOTE_SHORT;
  return confirmed ? null : NOT_CONFIRMED;
}

export function holdErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "reauth_required") return REAUTH_TEXT;
    if (e.code === "super_admin_only") return "Снять запрет может только суперадмин.";
    switch (e.data.detail) {
      case "note_short":
        return NOTE_SHORT;
      case "not_confirmed":
        return NOT_CONFIRMED;
      case "import_needed":
        return "Сначала повторите загрузку статей: после включения запрета и не раньше чем за час до снятия. Загрузка с ошибкой не засчитывается.";
      case "base_changed":
        return "Базу восстановили или перенесли уже после включения запрета. Сначала включите запрет заново командой restore-hold (инструкция в шаге 1), затем повторите загрузку статей.";
    }
  }
  return errorText(e);
}
