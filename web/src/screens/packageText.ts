import type { PackageMonth, PackageReason, PackageView } from "../api/types";

/** Причина недовыполнения словами; сервер называет ее только из фактов базы (Issue #601). */
export const PACKAGE_REASON_TEXT: Record<PackageReason, string> = {
  waiting_client_approval: "Статьи ждут вашего согласования.",
  waiting_site_merge: "Статьи подготовлены и ждут слияния на вашем сайте: пока не слито, статья не считается вышедшей.",
  publication_problem: "У части статей публикация не вышла и ждет проверки.",
  approved_in_queue: "Согласованные статьи стоят в очереди на публикацию.",
  publishing_paused: "Выпуск статей приостановлен командой Echo AI.",
  publishing_paused_client: "Выпуск статей приостановлен с вашей стороны. Паузу снимает тот, кто ее поставил, в настройках публикации: после этого согласованные статьи пойдут в очередь.",
  revision_requested: "Часть статей вернулась на доработку по вашей просьбе.",
  no_publish_target: "Согласованные статьи некуда выпускать: доступ к сайту не подключен или с ним есть проблема. Состояние смотрите в «Подключениях».",
  tilda_setup_pending: "Согласованные статьи ждут, пока мы закончим настройку подключения к блогу на Тильде. От вас ничего не нужно.",
  no_articles_prepared: "Статьи еще не подготовлены.",
};

export const MONTH_STATE_TEXT: Record<PackageMonth["state"], string> = {
  past: "прошел",
  current: "идет",
  future: "еще не начался",
};

/** Число или «нет данных»: у месяца, который еще не начался, счетчика нет, это не ноль. */
export function countText(v: number | null): string {
  return v === null ? "нет данных" : String(v);
}

/** Строка о перенесенном: что недовыполнено в месяце и куда перешло. Пустая, если переноса нет. */
export function carryText(m: PackageMonth): string {
  if (m.state === "future") return "";
  const out: string[] = [];
  if (m.carried_in !== null && m.carried_in > 0) out.push(m.n === 1 ? `остаток прежнего тарифа: ${m.carried_in}` : `перенесено из прошлого месяца: ${m.carried_in}`);
  if (m.carried_out !== null && m.carried_out > 0) out.push(`переходит на следующий месяц: ${m.carried_out}`);
  return out.join("; ");
}

/** Итог «осталось выпустить» одной фразой; без данных пакет еще не начался. */
export function remainingText(v: PackageView): string {
  const t = v.totals;
  if (!t || t.remaining === null || t.published === null) return "Пакет еще не начался: счет статей пока не ведется.";
  if (v.after_term) {
    const a = v.after_term;
    return a.remaining > 0
      ? `Срок прошел, осталось выпустить ${a.remaining} из ${a.remaining_at_end} статей. Они выходят после срока без доплаты.`
      : "Срок прошел, все оплаченные статьи вышли.";
  }
  return t.remaining > 0 ? `Вышло ${t.published} из ${t.obligation}, осталось ${t.remaining}.` : `Вышли все ${t.obligation} статей пакета.`;
}

export function planLabel(title: string, perMonth: number, term: number): string {
  return `${title}: ${perMonth} в месяц, ${term} мес`; // точку ставит фраза, куда вставлен тариф («6 мес. Начало …»)
}

/** Ошибки админки тарифов и пакета словами. */
export const PACKAGE_ERROR_TEXT: Record<string, string> = {
  title_taken: "Тариф с таким названием уже есть.",
  bad_title: "Название: от 1 до 80 знаков без служебных символов.",
  bad_articles: "Статей в месяц: целое число от 1 до 60.",
  bad_term: "Срок: целое число месяцев от 1 до 36.",
  plan_not_found: "Такого тарифа нет. Обновите страницу.",
  plan_inactive: "Тариф выключен: нового клиента на него не назначить.",
  bad_start: "Дата начала: ГГГГ-ММ-ДД, не раньше чем год назад и не позже чем через год.",
  no_package: "У клиента нет назначенного тарифа.",
  not_found: "Не найдено. Обновите страницу.",
  bad_start_replace: "При замене начавшегося пакета дата начала: не раньше начала прежнего пакета и не позже сегодняшней (иначе статьи потеряются или посчитаются дважды).",
  carry_too_large: "Остаток для переноса больше 2160 статей. Уберите перенос: остаток нужно учесть вручную.",
  nothing_to_change: "Нечего менять.",
  reauth_required: "Для изменения нужен свежий вход с кодом: войдите по коду заново и повторите.",
};
