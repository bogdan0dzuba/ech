import type { HomeResults, PackageView, PublishConnection, PublishingState, StrategyState } from "../../api/types";
import { fmtDate, plural } from "../../ui/kit";
import { NUMBERS_WAIT_NOTE, RELEASE_STOP_NOTE } from "../../ui/status";
import { atLeast, hasUnnamed } from "../../unnamed";
import { awaitsText, PACKAGE_REASON_TEXT } from "../packageText";

/**
 * Блок «Ваш пакет и ход работы» на Главной (приоритет 6 владельца 18.12, docs/HOME-RESULTS.md): за что клиент платит,
 * что уже вышло, что делаем сейчас, что ждет его согласия, когда следующая публикация. Только факты ответов
 * `GET /api/package` и `GET /api/home/results`: нет ответа это «нет данных», а не ноль; цен и обещаний позиций нет.
 */

export interface PackageFact {
  id: "plan" | "done" | "now" | "approve" | "next" | "result";
  label: string;
  /** Главная строка: число или короткая фраза. */
  value: string;
  /** Пояснение мелким шрифтом. */
  note?: string;
  /** Нет данных или нечего показывать: значение приглушено. */
  muted?: boolean;
  link?: { to: string; text: string };
  /** Полоса прогресса: вышло из обязательства пакета. */
  progress?: { done: number; total: number };
}

const ddmm = (iso: string) => (/^\d{4}-\d{2}-\d{2}/.test(iso) ? `${iso.slice(8, 10)}.${iso.slice(5, 7)}` : iso);
const arts = (n: number) => plural(n, "статья", "статьи", "статей");

/** Причины остановки выпуска. Сервер отдает `reasons` пакета только при отставании от графика, поэтому остановку берем из данных Главной. */
export type Stop = "site_off" | "format_pending" | "publishing_paused" | "publishing_paused_client" | "no_publish_target" | "tilda_setup_pending" | "manual_section" | "publisher_hold" | "publisher_off" | "blog_dns" | "blog_address";
const PACKAGE_STOPS: Stop[] = ["publishing_paused", "publishing_paused_client", "no_publish_target", "tilda_setup_pending"];

export const STOP_TEXT: Record<Stop, string> = {
  ...PACKAGE_REASON_TEXT,
  site_off: "Сайт отключен владельцем проекта: вся работа по сайту на паузе, статьи не выходят.",
  format_pending: "Согласованные статьи ждут подтверждения их формата. Чего не хватает, написано на экране «Подключение блога».",
  manual_section: "Статьи в раздел вашего сайта ставите вы сами: автоматически они не выходят.",
  publisher_hold: "Автопубликация остановлена после восстановления базы: статьи сами не выйдут, пока команда Echo AI не снимет запрет. От вас ничего не нужно.",
  publisher_off: "Автоматическая публикация статей сейчас не работает. Возобновить ее должна команда Echo AI. От вас ничего не нужно.",
  blog_dns: "Блог пока не откроется: мешает запись домена. Что исправить, написано на экране «Подключение блога».",
  blog_address: "Блог пока не откроется: его адрес не готов с нашей стороны. Записи домена менять не нужно.",
};

/**
 * Почему выпуск стоит, если стоит: сайт отключен; пауза выпуска (клиентом или командой); место публикации не готово
 * (единый статус `GET /api/publish-connection`); запасной источник `reasons` пакета. null: причин нет.
 * Неизвестное состояние паузы или места публикации не равно «не стоит»: строка сама говорит, чего не знает.
 */
export function stopReason(i: { siteOff: boolean; paused: PublishingState["paused"] | undefined; connection: (Pick<PublishConnection, "state" | "publisher"> & Partial<Pick<PublishConnection, "fix" | "reason">>) | undefined; reasons: PackageView["reasons"] | undefined }): Stop | null {
  if (i.siteOff) return "site_off";
  if (i.paused) return i.paused.by === "client" ? "publishing_paused_client" : "publishing_paused";
  const c = i.connection;
  if (c?.fix === "blog_dns") return "blog_dns";
  if (c?.reason === "blog_address") return "blog_address";
  if (c?.state === "team_pending" && c.reason === "format_pending") return "format_pending";
  if (c?.state === "team_pending") return "tilda_setup_pending";
  if (c?.state === "manual") return "manual_section"; // раздел сайта без доступа: статью ставит клиент
  if (c?.state === "action_required" || c?.state === "error" || c?.state === "developer_pending") return "no_publish_target";
  // подключение в порядке, но сам публикатор не работает: запрет после восстановления базы или не запускался дольше 30 минут
  if (c?.publisher === "hold") return "publisher_hold";
  if (c?.publisher === "off") return "publisher_off";
  return PACKAGE_STOPS.find((r) => (i.reasons as string[] | undefined)?.includes(r)) ?? null;
}

/** «Ваш пакет»: название, статей в месяц, срок. Без цен (клиенту цены не показываются). */
export function planFact(v: PackageView): PackageFact {
  const p = v.package;
  if (!p) {
    return { id: "plan", label: "Ваш пакет", value: "Действующего тарифа нет", muted: true, note: "Тариф назначает команда Echo AI. Учет статей идет с даты начала работы." };
  }
  const to = v.ends_on ? `, до ${fmtDate(v.ends_on)}` : "";
  const carry = p.opening_balance > 0 ? ` Перенесено из прежнего тарифа: ${p.opening_balance}.` : "";
  return {
    id: "plan",
    label: "Ваш пакет",
    value: `${p.title}: ${arts(p.articles_per_month)} в месяц`,
    note: `Срок ${plural(p.term_months, "месяц", "месяца", "месяцев")}${p.awaits_first_article ? `. ${awaitsText(p.started_on)}` : `, с ${fmtDate(p.started_on)}${to}.`}${carry}`,
    link: { to: "/settings", text: "Пакет по месяцам" },
  };
}

/** «Уже сделано»: вышло из обязательства пакета и остаток. Пакет не начался: так и пишем, не ноль. */
export function doneFact(v: PackageView): PackageFact | null {
  const p = v.package;
  if (!p) return null;
  const t = v.totals;
  if (!t || t.published === null || t.remaining === null) {
    return { id: "done", label: "Уже сделано", value: "Пакет еще не начался", muted: true, note: `Работа начинается ${fmtDate(p.started_on)}: до этой даты статьи по пакету не считаются.` };
  }
  const progress = { done: Math.min(t.published, t.obligation), total: t.obligation };
  if (v.after_term) {
    const a = v.after_term;
    return {
      id: "done",
      label: "Уже сделано",
      value: `Вышло ${t.published} из ${t.obligation}`,
      note: a.remaining > 0 ? `Срок пакета прошел, осталось выпустить ${arts(a.remaining)}: они выходят без доплаты.` : "Срок пакета прошел, все оплаченные статьи вышли.",
      progress,
      link: { to: "/published", text: "Все вышедшие" },
    };
  }
  const month = v.months.find((m) => m.state === "current");
  // при опережении графика обязательство месяца 0: «вышло 1 из 0» не пишем
  const monthNote = month && month.due !== null && month.due > 0 && month.published !== null ? ` В этом месяце вышло ${month.published} из ${month.due}.` : "";
  return {
    id: "done",
    label: "Уже сделано",
    value: `Вышло ${t.published} из ${t.obligation}`,
    note: (t.remaining > 0 ? `Осталось выпустить ${arts(t.remaining)}.` : "Вышли все статьи пакета.") + monthNote,
    progress,
    link: { to: "/published", text: "Все вышедшие" },
  };
}

/** «Делаем сейчас»: где статьи, которых еще нет на сайте. Счетчики сервер считает по базе. */
export function nowFact(v: PackageView): PackageFact | null {
  if (!v.package) return null;
  const p = v.pipeline;
  if (!p) return { id: "now", label: "Делаем сейчас", value: `Учет по пакету начнется ${fmtDate(v.package.started_on)}`, muted: true };
  const parts: string[] = [];
  if (p.queued > 0) parts.push(`в очереди на выход: ${p.queued}`);
  if (p.awaiting_site_merge > 0) parts.push(`ждут слияния на вашем сайте: ${p.awaiting_site_merge}`);
  if (p.revision > 0) parts.push(`дорабатываем по вашим правкам: ${p.revision}`);
  if (p.publish_problem > 0) parts.push(`проверяем публикацию: ${p.publish_problem}`);
  if (parts.length === 0) {
    return { id: "now", label: "Делаем сейчас", value: "Статей в очереди и на доработке нет", muted: true, note: "Статьи на согласовании показаны отдельно." };
  }
  const total = p.queued + p.awaiting_site_merge + p.revision + p.publish_problem;
  return { id: "now", label: "Делаем сейчас", value: arts(total), note: `${parts.join("; ")}.`, link: { to: "/articles", text: "Статьи" } };
}

/**
 * «Ждет вашего согласия»: статьи (список статей Главной) и правки статей (сводка). Не загрузилось: «нет данных», не ноль;
 * «ничего» только когда известны обе половины.
 */
export function approveFact(waiting: number | null, edits: number | null, canDecide = true): PackageFact {
  const label = canDecide ? "Ждет вашего согласия" : "На согласовании";
  const parts: string[] = [];
  if (waiting !== null && waiting > 0) parts.push(`${arts(waiting)} на согласовании`);
  if (edits !== null && edits > 0) parts.push(plural(edits, "правка статьи", "правки статей", "правок статей"));
  if (parts.length > 0) {
    const fact: PackageFact = { id: "approve", label, value: parts.join(", ") };
    if (!canDecide) return fact;
    const link = waiting && waiting > 0 ? { to: "/articles", text: "Открыть статьи" } : { to: "/edit", text: "Открыть правки" };
    return { ...fact, link };
  }
  if (waiting !== null && edits !== null) return { id: "approve", label, value: "Ничего", muted: true, note: canDecide ? "Согласовывать сейчас нечего." : "Материалов на согласовании нет." };
  const unknown = waiting === null && edits === null ? "статьи и правки статей" : waiting === null ? "статьи" : "правки статей";
  return { id: "approve", label, value: "Нет данных", muted: true, note: `Не загрузилось: ${unknown}.` };
}

/** «Следующая публикация»: ближайшая по графику; причина, если выпуск стоит; «дата не назначена», если дат нет. `unknown`: что не удалось узнать об остановке. */
export function nextFact(planned: HomeResults["planned"] | null, today: string, stop: Stop | null, unknown: string[] = []): PackageFact {
  const label = "Следующая публикация";
  if (stop) return { id: "next", label, value: "Сейчас не выходит", muted: true, note: STOP_TEXT[stop] };
  if (!planned) return { id: "next", label, value: "Нет данных", muted: true, note: "Расписание не загрузилось." };
  const caveat = unknown.length > 0 ? `Не удалось проверить: ${unknown.join(", ")}.` : "";
  const join = (...parts: string[]) => parts.filter(Boolean).join(" ");
  if (planned.queue_total === 0) return { id: "next", label, value: "Пока не запланирована", muted: true, note: join("Согласованных статей в очереди нет.", caveat) };
  // очередь сервера отсортирована по дате выхода, статьи без даты в конце: берем самую раннюю по дате среди показанных
  const dated = planned.queue.filter((q) => q.state === "scheduled" && q.after).sort((a, b) => (a.after as string).localeCompare(b.after as string));
  const first = dated[0];
  const held = planned.queue.find((q) => q.stopped)?.stopped;
  if (held && held !== "merge") return { id: "next", label, value: "Сейчас не выходит", muted: true, note: join(RELEASE_STOP_NOTE[held], caveat) };
  const waits = planned.queue.find((q) => q.waits_numbers);
  if (waits) return { id: "next", label, value: "Ждем числа сайта", note: join(`${waits.title}.`, NUMBERS_WAIT_NOTE, caveat) };
  if (first && first.after) {
    return { id: "next", label, value: first.after <= today ? "В ближайшее время" : ddmm(first.after), note: held ? join(`${first.title}.`, RELEASE_STOP_NOTE[held], caveat) : caveat ? `${first.title}. ${caveat}` : first.title };
  }
  return { id: "next", label, value: "Дата пока не назначена", muted: true, note: join(`В очереди ${arts(planned.queue_total)}: готовим к выходу или ждем слияния на сайте.`, caveat) };
}

/**
 * День первой статьи для «Обзора», пока не вышла ни одна: из очереди выпуска, а без нее из согласованного плана тем.
 * Только будущий день и только когда расписанию можно верить: выпуск не стоит, ничего не просрочено и не ждет клиента,
 * план не устарел по брифу или адресу (по такому не пишут, strategy_service.approved_plan). Иначе null.
 */
export function firstArticleDay(planned: HomeResults["planned"] | null, state: Pick<StrategyState, "strategy" | "stale"> | null, today: string, stop: Stop | null): string | null {
  if (stop || !planned || !planned.package) return null;
  if (planned.queue.some((q) => q.stopped || q.waits_numbers || q.state === "awaiting_merge")) return null;
  // ближайший день, только если он еще впереди: прошедший или сегодняшний не заменяем следующим, чтобы не прятать задержку
  const soonest = (days: (string | null)[]) => {
    const first = days.filter((d): d is string => Boolean(d)).sort()[0];
    return first && first > today ? ddmm(first) : null;
  };
  if (planned.queue_total > 0) return soonest(planned.queue.filter((q) => q.state === "scheduled").map((q) => q.after));
  const view = state?.strategy?.approved ? state.strategy.plan : null;
  if (!view || view.schedule.basis !== "approved" || state!.stale.some((x) => x === "brief_changed" || x === "site_changed")) return null;
  const items = view.items.filter((i) => !["rejected", "withdrawn", "page_update"].includes(i.stage));
  if (items.some((i) => i.late || i.needs_client)) return null;
  return soonest(items.map((i) => i.date));
}

/** «Результат»: визиты из поиска через статьи за выбранный период; нет числа: причина в блоке результатов ниже. */
export function resultFact(res: HomeResults | undefined, periodLabel: string, siteOff = false): PackageFact {
  const label = "Результат статей";
  const m = res?.results.articles.metrika;
  const visits = m && m.status === "ok" ? m.values.visits : null;
  if (visits !== null && visits !== undefined) {
    const forms: [string, string, string] = hasUnnamed(m!.unnamed, "visits") ? ["визита", "визитов", "визитов"] : ["визит", "визита", "визитов"];
    const w = plural(visits, ...forms).replace(/^\d+/, "").trim();
    return { id: "result", label, value: `${atLeast(visits.toLocaleString("ru-RU"), m!.unnamed, "visits")} ${w} из поиска`, note: `Через статьи Echo AI, период: ${periodLabel.toLowerCase()}. Остальные числа ниже.` };
  }
  return { id: "result", label, value: "Чисел пока нет", muted: true, note: siteOff ? "Сбор чисел на паузе." : "Причина, почему их нет, написана в блоке «Работа и результаты» ниже." };
}
