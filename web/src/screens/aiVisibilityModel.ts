import type { AiAnswerFlags, AiBots, AiBotsState, AiQuestionRow, AiResults, AiRunRow, AiSystemRow, ArticlesAi, TrafficAi } from "../api/types";
import { fmtDate, plural } from "../ui/kit";
import { reasonText } from "./siteHealthModel";

/**
 * Раздел «Нейросети» (Issue #610, решение 159). Клиенту имена систем без технических слов; что ответ сервиса для
 * разработчиков не равен ответу приложения, говорит одна фраза над карточками (docs/AI-VISIBILITY.md, 3.2).
 * Незнакомое имя показываем как есть.
 */
const SYSTEM_TITLE: Record<string, string> = {
  alice: "Алиса AI",
  chatgpt: "ChatGPT",
  perplexity: "Perplexity",
  gemini: "Gemini",
  deepseek: "DeepSeek",
  gigachat: "ГигаЧат",
};

export function systemTitle(s: Pick<AiSystemRow, "system" | "kind">): string {
  const base = SYSTEM_TITLE[s.system] ?? s.system;
  return s.kind === "model" ? `${base} без поиска` : base;
}

/** Модель и версия как пришли от системы: «модель X, версия Y». Нет данных: пусто. */
export function modelText(model: string | null, version?: string | null): string {
  if (!model) return "";
  return version && version !== model ? `модель ${model}, версия ${version}` : `модель ${model}`;
}

/** Регион только словами: код вида ru-RU или 213 клиенту ничего не говорит, его не выводим. */
export function regionText(region: string | null): string {
  return region && /[А-Яа-яЁё]/.test(region) ? region : "";
}

/** Доля в процентах. null = «нет данных», а не 0%; причину говорит noteText. */
export function pct(v: number | null): string {
  return v === null ? "нет данных" : `${Math.round(v * 100)}%`;
}

/** Почему у замера нет доли: одной фразой. */
export function noteText(r: Pick<AiRunRow, "conclusion" | "note" | "general_answered" | "general_total">): string | null {
  if (r.conclusion) return null;
  if (r.note === "limit") return "Замер прерван, данных для вывода нет.";
  if (r.note === "small_sample") return `Мало ответов для вывода: ${r.general_answered} из ${r.general_total}.`;
  return "Замер не завершен.";
}

/** Итог одной системы над таблицей: в скольких полных ответах о нише вас назвали и сколько было в прошлый раз. */
export interface AiHeadline {
  key: string;
  title: string;
  named: number;
  total: number;
  /** Прошлый замер с выводом по тем же вопросам; иначе сравнивать нельзя. */
  was: { named: number; total: number } | null;
  /** Дата, если это не последний замер системы: последний остался без вывода. */
  olderDate: string | null;
  /** Замер по прежнему списку вопросов. */
  oldQuestions: boolean;
}

const counted = (r: AiRunRow) => ({ named: Math.round((r.mention_share ?? 0) * r.general_answered), total: r.general_answered });

/** Правила выборки прежние (решение 141): только замеры с выводом, каждая система отдельно, сравнение внутри одного списка вопросов. */
export function headlines(systems: AiSystemRow[], current: number | null): AiHeadline[] {
  return systems.flatMap((s) => {
    const good = s.history.filter((r) => r.conclusion && r.mention_share !== null && r.general_answered > 0);
    const [run] = good;
    if (!run) return [];
    const before = good.slice(1).find((r) => r.panel_version === run.panel_version);
    return [{ key: `${s.system}-${s.kind}`, title: systemTitle(s), ...counted(run), was: before ? counted(before) : null, olderDate: run === s.history[0] ? null : run.measured_on, oldQuestions: run.panel_version !== current }];
  });
}

/** Вопрос, в ответе на который вас не назвала хотя бы одна система. Нет данных это не «не назвали». */
export function notNamed(q: Pick<AiQuestionRow, "answers">): boolean {
  return q.answers.some((a) => a.mentioned === false);
}

/**
 * Вопросы о нише без упоминания: сколько из тех, на которые есть ответ. Считаем только системы, у которых последний
 * замер дал вывод по нынешнему списку вопросов: по одному ответу «все хорошо» или «все плохо» не говорим.
 * allNamed: вас назвали везде, включая системы, где ответов для вывода мало или вывод есть только у старого замера.
 */
export function missing(r: Pick<AiResults, "questions" | "systems" | "panel_version">): { missed: number; asked: number; systems: number; allNamed: boolean } {
  const good = new Set(r.systems.filter(({ history: [last] }) => last?.conclusion && last.panel_version === r.panel_version).map((s) => `${s.system}-${s.kind}`));
  const general = r.questions.filter((q) => q.kind === "general");
  const asked = general
    .map((q) => ({ answers: q.answers.filter((a) => good.has(`${a.system}-${a.kind}`) && a.mentioned !== null) }))
    .filter((q) => q.answers.length > 0);
  const allNamed = asked.length > 0 && !general.some(notNamed) && headlines(r.systems, r.panel_version).every((l) => !l.olderDate && !l.oldQuestions);
  return { missed: asked.filter(notNamed).length, asked: asked.length, systems: good.size, allNamed };
}

/** Значок ответа на вопрос: упоминает, не упоминает, ответ оборван, нет ответа. «Нет ответа» и оборванный ответ без находки не равны «не упоминает». */
export function flagText(a: Pick<AiAnswerFlags, "status" | "mentioned" | "linked">): { label: string; tone?: "ok" } {
  if (a.mentioned === true) return { label: a.linked ? "упоминает, ссылка на сайт" : "упоминает", tone: "ok" };
  // источник ответа ведет на ваш сайт, хотя названия в тексте нет: это не «не упоминает»
  if (a.linked === true) return { label: "ссылка на сайт", tone: "ok" };
  if (a.mentioned === false) return { label: "не упоминает" };
  // оборванный ответ без находки: текст есть, но вывода по нему нет; «нет ответа» только когда ответа нет
  if (a.status === "partial" || a.status === "ok") return { label: "ответ оборван" };
  return { label: "нет ответа" };
}

/** Источник ответа ссылкой только с http(s): адрес пришел от внешней системы. */
export function safeHref(url: string): string | null {
  try {
    const u = new URL(url);
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
  } catch {
    return null;
  }
}

/** Пометки прошлых замеров: у каждого замера по другой версии вопросов, чем у верхнего (сравнивать нельзя). */
export function otherQuestions(history: Pick<AiRunRow, "panel_version">[]): boolean[] {
  const top = history[0]?.panel_version;
  return history.map((h) => h.panel_version !== top);
}

/**
 * Роботы на статьях (Issue #611, docs/AI-BOTS.md). Визит робота не цитирование и не рекомендация: так подписан блок.
 * Состояния без чисел говорят «нет данных», а не ноль.
 */
export const BOTS_STATE_TEXT: Record<Exclude<AiBotsState, "ok">, string> = {
  no_blog: "Нет данных. Заходы роботов мы считаем только у блога на нашем поддомене, а у вашего сайта такого блога нет.",
  blog_not_live: "Нет данных. Блог на нашем поддомене еще не запущен, заходы пока не считаются.",
  no_collector: "Нет данных. Подсчет заходов еще не запускался, числа появятся после его первого запуска.",
  unknown: "Нет данных. Ответ сервера не удалось прочитать.",
};

/**
 * «Нет данных» блока роботов. Статьи выходят в разделе сайта клиента (blog_place = path, решение 768): поддомена у нас
 * нет и не будет, поэтому «блог на нашем поддомене еще не запущен» сбивал с толку (Лида, 18.12). Говорим, почему чисел
 * нет и что их не будет без журнала хостинга клиента, а не обещаем запуск поддомена.
 */
export function botsEmptyText(state: Exclude<AiBotsState, "ok">, blogPlace: string | null, blogUrl: string | null): string {
  if ((state === "no_blog" || state === "blog_not_live") && blogPlace === "path") {
    return `Нет данных. Статьи выходят в разделе вашего сайта${blogUrl ? ` (${blogUrl})` : ""}: эти страницы раздает ваш хостинг, а заходы роботов мы видим только на своем сервере. От вас ничего не нужно, но и чисел здесь не будет.`;
  }
  return BOTS_STATE_TEXT[state];
}

/** Заходы роботов нейросетей отдельно от поисковых роботов: Googlebot и подобные не нейросеть. */
export function botsTotals(b: Pick<AiBots, "classes">): { ai: number; search: number } {
  let ai = 0;
  let search = 0;
  for (const c of b.classes) {
    if (c.class === "search") search += c.hits;
    else ai += c.hits;
  }
  return { ai, search };
}

/** Число заходов, склоненное: «1 заход, 2 захода, 5 заходов». */
export function hitsText(n: number): string {
  const a = n % 100;
  const b = n % 10;
  const w = a > 10 && a < 20 ? "заходов" : b === 1 ? "заход" : b > 1 && b < 5 ? "захода" : "заходов";
  return `${n} ${w}`;
}

/**
 * Люди из нейросетей (Issue #613, решение 149): объяснение к статусу ответа простыми словами. Коды этого экрана
 * (нет визитов, неполное окно) заданы здесь, остальные общие с «Здоровьем сайта».
 */
export function trafficReasonText(t: Pick<TrafficAi, "status" | "reason">): string | null {
  if (t.reason === "no_visits_yet") return "У счетчика Метрики пока не было ни одного визита, поэтому чисел нет. Это не ноль.";
  if (t.reason === "incomplete_window") return "За часть периода данные еще не собраны, поэтому числа не показываем: неполная сумма была бы неверной.";
  if (t.reason === "no_visits_in_window") return "За период Метрика не насчитала ни одного визита на сайт. Проверьте, что счетчик стоит на сайте.";
  return reasonText({ status: t.status, reason: t.reason, key: "goals" });
}

const NEEDS_ACCESS = new Set(["forbidden", "scope_missing", "token_rejected"]);

/**
 * Статьи в ответах ИИ Google (Issue #2036): одна фраза над таблицей. null: сказать нечего (статей еще нет) или причину уже
 * назвала карточка источника (Google не подключен, сайт не выбран, нет доступа).
 */
export function articlesAiText(d: ArticlesAi): string | null {
  if (d.status === "ok" && d.articles !== null && d.shown !== null) {
    const days = d.from && d.to ? ` (${fmtDate(d.from)} - ${fmtDate(d.to)})` : "";
    if (d.shown > 0) return `За 28 дней${days} Google показал в ответах ИИ ${d.shown} из ${plural(d.articles, "статьи", "статей", "статей")}.`;
    return `За 28 дней${days} Google пока не показывал ваши статьи в ответах ИИ. Мы проверили ${plural(d.articles, "статью", "статьи", "статей")}, числа обновляем сами.`;
  }
  // без доступа сам сбор не наладится, что сделать, написано в карточке источника выше
  if (d.status === "error" && NEEDS_ACCESS.has(d.last_error ?? "")) return null;
  if (d.status === "error") return "Google не отдал числа по статьям. Попробуем снова сами, делать ничего не нужно.";
  if (d.reason === "not_collected_yet") return "Числа по статьям появятся после следующего сбора, он идет раз в сутки.";
  if (d.reason === "other_site") return "Статьи выходят не на том сайте, который выбран в Search Console, поэтому Google не скажет, показывал ли он их.";
  return null;
}

/** Оговорка под фразой: числа старые. Обе причины сразу не пишем, важнее сбой. */
export function articlesAiNote(d: ArticlesAi): string | null {
  if (d.status !== "ok") return null;
  if (d.last_error) return "Последнее обновление не удалось, показаны прежние числа.";
  return d.stale ? "Числа могли устареть, обновим их сами." : null;
}
