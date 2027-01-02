// Запрет отправки после простоя или восстановления базы: тексты блока «Отправка остановлена» (Issue #2126) и включения запрета человеком (Issue #2176).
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

export const NOT_READY = "В базе нет записи о публикаторе. Кнопка снятия появится, когда запрет включит его ближайший запуск или вы сами кнопкой ниже.";

/** Чем повторить загрузку статей. Порядок и условия: docs/BACKUP.md, «Повторный импорт до снятия запрета». */
export const IMPORTS: Record<ImportSource, { name: string; how: string; url: string; link: string }> = {
  release: { name: "Статьи Echo AI", how: "действие import-content. Если запуск откажет из-за версии, сначала выкатите на сервер последнюю версию main", url: `${REPO}/actions/workflows/launch-api.yml`, link: "«Запуск API»" },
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
/** Почему включить запрет надо человеку, даже если он уже действует. */
export function holdLead(g: PublisherGuard): string {
  // записи нет (guard_missing): запрета по времени еще не было, включается впервые
  if (g.hold_since === null) return "Базу восстановили из копии или сервер откатили к снимку? Включите запрет отправки, иначе посты могут выйти второй раз.";
  if (isGap(g)) return "Сервер откатывали к снимку или базу восстанавливали из копии? Не снимайте запрет, а сначала включите его заново, иначе посты могут выйти второй раз.";
  if (g.hold_reason === "manual") return "Базу восстановили еще раз? Включите запрет заново.";
  return "Запрет включился сам. После восстановления базы его все равно включают вручную и называют время копии.";
}
export const HOLD_AFTER = "У всех клиентов остановятся статьи, отчеты, письма, настройка и правка сайтов. Снять запрет можно будет после новой загрузки статей. Статьи, которые сейчас на согласовании, сами уже не примутся: их решит клиент.";
export const HOLD_CONFIRM = "Базу восстановили из копии или сервер откатили к снимку";
export const HOLD_NOT_CONFIRMED = "Поставьте отметку: без нее запрет не включается.";
const NO_TIME = "Укажите дату и время копии.";
const FUTURE = "Время копии позже текущего. Проверьте дату, время и московский пояс.";
const TOO_OLD = "Копии старше года у нас нет. Проверьте год.";
const YEAR = 366 * 24 * 3600_000;

/** Начало окна для сервера из поля времени. В поле московское время, где бы ни сидел человек. */
export function windowStart(value: string, now: number): { iso: string; error?: undefined } | { iso?: undefined; error: string } {
  const at = Date.parse(`${value}+03:00`);
  if (!/^\d{4,}-\d\d-\d\dT\d\d:\d\d/.test(value) || Number.isNaN(at)) return { error: NO_TIME };
  if (at > now) return { error: FUTURE };
  return at < now - YEAR ? { error: TOO_OLD } : { iso: new Date(at).toISOString() };
}

const NOT_CONFIRMED = "Поставьте отметку: без нее запрет не снимается.";
export const CHANGED = "Пока страница была открыта, запрет включили заново. Проверьте причину и время, затем повторите.";

/** Отказ включения. Нет ответа не значит «не включился». */
export const holdFailText = (e: unknown): string =>
  e instanceof ApiRequestError && e.status >= 400 && e.status < 500 ? holdErrorText(e) : `${holdErrorText(e)} Запрет мог включиться: сверьте время «Остановлена», прежде чем нажать еще раз.`;

/** Чего не хватает в форме, или null. */
export function formError(note: string, confirmed: boolean): string | null {
  if (visibleLength(note) < NOTE_MIN) return NOTE_SHORT;
  return confirmed ? null : NOT_CONFIRMED;
}

export function holdErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "reauth_required") return REAUTH_TEXT;
    if (e.code === "super_admin_only") return "Запретом отправки управляет только суперадмин.";
    switch (e.data.detail) {
      case "note_short":
        return NOTE_SHORT;
      case "not_confirmed":
        return NOT_CONFIRMED;
      case "import_needed":
        return "Сначала повторите загрузку статей: после включения запрета и не раньше чем за час до снятия. Загрузка с ошибкой не засчитывается.";
      case "bad_window":
        return FUTURE;
      case "base_changed":
        return "Базу восстановили или перенесли уже после включения запрета. Сначала включите запрет заново кнопкой в шаге 1, затем повторите загрузку статей.";
    }
  }
  return errorText(e);
}
