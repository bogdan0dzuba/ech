import type { AiAnswerFlags, AiRunRow, AiSystemRow } from "../api/types";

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

/** Доля в процентах. null = «вывода нет», а не 0%. */
export function pct(v: number | null): string {
  return v === null ? "вывода нет" : `${Math.round(v * 100)}%`;
}

/** Почему у замера нет доли: одной фразой. */
export function noteText(r: Pick<AiRunRow, "conclusion" | "note" | "general_answered" | "general_total">): string | null {
  if (r.conclusion) return null;
  if (r.note === "limit") return "Замер прерван, данных для вывода нет.";
  if (r.note === "small_sample") return `Ответов ${r.general_answered} из ${r.general_total}: для вывода нужно не меньше трех четвертей.`;
  return "Замер не завершен.";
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
