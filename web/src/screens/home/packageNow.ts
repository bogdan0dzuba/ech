import type { HomeResults, PackageView } from "../../api/types";
import { fmtDate, plural } from "../../ui/kit";
import { PACKAGE_REASON_TEXT } from "../packageText";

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

/** Причины, из-за которых согласованная статья не выйдет: тогда вместо даты говорим о причине. */
const STOPPERS = ["publishing_paused", "publishing_paused_client", "no_publish_target", "tilda_setup_pending"] as const;

/** «Ваш пакет»: название, статей в месяц, срок. Без цен (клиенту цены не показываются). */
export function planFact(v: PackageView): PackageFact {
  const p = v.package;
  if (!p) {
    return { id: "plan", label: "Ваш пакет", value: "Тариф еще не назначен", muted: true, note: "Тариф назначает команда Echo AI. Учет статей начнется с даты начала работы." };
  }
  const to = v.ends_on ? `, до ${fmtDate(v.ends_on)}` : "";
  const carry = p.opening_balance > 0 ? ` Перенесено из прежнего тарифа: ${p.opening_balance}.` : "";
  return {
    id: "plan",
    label: "Ваш пакет",
    value: `${p.title}: ${arts(p.articles_per_month)} в месяц`,
    note: `Срок ${plural(p.term_months, "месяц", "месяца", "месяцев")}, с ${fmtDate(p.started_on)}${to}.${carry}`,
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
  const monthNote = month && month.due !== null && month.published !== null ? ` В этом месяце вышло ${month.published} из ${month.due}.` : "";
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
  if (!p) return { id: "now", label: "Делаем сейчас", value: "Работа еще не началась", muted: true };
  const parts: string[] = [];
  if (p.queued > 0) parts.push(`в очереди на выход: ${p.queued}`);
  if (p.awaiting_site_merge > 0) parts.push(`ждут слияния на вашем сайте: ${p.awaiting_site_merge}`);
  if (p.revision > 0) parts.push(`дорабатываем по вашим правкам: ${p.revision}`);
  if (p.publish_problem > 0) parts.push(`проверяем публикацию: ${p.publish_problem}`);
  if (parts.length === 0) {
    return { id: "now", label: "Делаем сейчас", value: "Статей в очереди и на доработке нет", muted: true, note: "Статья на вашем согласовании учтена в соседней строке." };
  }
  const total = p.queued + p.awaiting_site_merge + p.revision + p.publish_problem;
  return { id: "now", label: "Делаем сейчас", value: arts(total), note: `${parts.join("; ")}.`, link: { to: "/articles", text: "Статьи" } };
}

/**
 * «Ждет вашего согласия»: статьи (список статей Главной) и правки страниц (сводка). Не загрузилось: «нет данных», не ноль;
 * «ничего» только когда известны обе половины.
 */
export function approveFact(waiting: number | null, edits: number | null): PackageFact {
  const label = "Ждет вашего согласия";
  const parts: string[] = [];
  if (waiting !== null && waiting > 0) parts.push(`${arts(waiting)} на согласовании`);
  if (edits !== null && edits > 0) parts.push(plural(edits, "правка страницы", "правки страниц", "правок страниц"));
  if (parts.length > 0) {
    return { id: "approve", label, value: parts.join(", "), link: waiting && waiting > 0 ? { to: "/articles", text: "Открыть статьи" } : { to: "/edit", text: "Открыть правки" } };
  }
  if (waiting !== null && edits !== null) return { id: "approve", label, value: "Ничего", muted: true, note: "Согласовывать сейчас нечего." };
  const unknown = waiting === null && edits === null ? "статьи и правки страниц" : waiting === null ? "статьи" : "правки страниц";
  return { id: "approve", label, value: "Нет данных", muted: true, note: `Не загрузилось: ${unknown}.` };
}

/** «Следующая публикация»: ближайшая по графику; причина, если выпуск стоит; «дата не назначена», если дат нет. */
export function nextFact(v: PackageView | null, planned: HomeResults["planned"] | null, today: string): PackageFact {
  const label = "Следующая публикация";
  const stop = v?.reasons.find((r) => (STOPPERS as readonly string[]).includes(r));
  if (stop) return { id: "next", label, value: "Сейчас не выходит", muted: true, note: PACKAGE_REASON_TEXT[stop] };
  if (!planned) return { id: "next", label, value: "Нет данных", muted: true, note: "Расписание не загрузилось." };
  if (planned.queue_total === 0) return { id: "next", label, value: "Пока не запланирована", muted: true, note: "Согласованных статей в очереди нет." };
  // очередь сервера отсортирована по дате выхода, статьи без даты в конце: берем самую раннюю по дате среди показанных
  const dated = planned.queue.filter((q) => q.state === "scheduled" && q.after).sort((a, b) => (a.after as string).localeCompare(b.after as string));
  const first = dated[0];
  if (first && first.after) {
    return { id: "next", label, value: first.after <= today ? "В ближайшее время" : ddmm(first.after), note: first.title };
  }
  return { id: "next", label, value: "Дата пока не назначена", muted: true, note: `В очереди ${arts(planned.queue_total)}: готовим к выходу или ждем слияния на сайте.` };
}

/** «Результат»: визиты из поиска через статьи за выбранный период; нет числа: причина в блоке результатов ниже. */
export function resultFact(res: HomeResults | undefined, periodLabel: string): PackageFact {
  const label = "Результат статей";
  const m = res?.results.articles.metrika;
  const visits = m && m.status === "ok" ? m.values.visits : null;
  if (visits !== null && visits !== undefined) {
    const w = plural(visits, "визит", "визита", "визитов").replace(/^\d+/, "").trim();
    return { id: "result", label, value: `${visits.toLocaleString("ru-RU")} ${w} из поиска`, note: `Через статьи Echo AI, период: ${periodLabel.toLowerCase()}. Остальные числа ниже.` };
  }
  return { id: "result", label, value: "Чисел пока нет", muted: true, note: "Причина, почему их нет, написана в блоке «Работа и результаты» ниже." };
}
