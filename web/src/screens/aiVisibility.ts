import type { AiAnswerFlags, AiRunRow, AiSystemRow } from "../api/types";

/**
 * Раздел «Нейросети» (Issue #610, решение 159). Подпись системы называет программный доступ, а не приложение: ответ API
 * не обязан совпадать с тем, что человек видит в приложении (docs/AI-VISIBILITY.md, 3.2). Незнакомое имя показываем как есть.
 */
const SYSTEM_TITLE: Record<string, string> = {
  alice: "Алиса AI, Yandex Search API",
  chatgpt: "ChatGPT, OpenAI API",
  perplexity: "Perplexity API",
  gemini: "Gemini API",
  deepseek: "DeepSeek API",
};

export function systemTitle(s: Pick<AiSystemRow, "system" | "kind">): string {
  const base = SYSTEM_TITLE[s.system] ?? s.system;
  return s.kind === "model" ? `${base}, без поиска` : base;
}

const SHORT: Record<string, string> = { alice: "Алиса", chatgpt: "ChatGPT", perplexity: "Perplexity", gemini: "Gemini", deepseek: "DeepSeek" };

/** Короткое имя для значков у вопроса. */
export function shortName(s: Pick<AiSystemRow, "system" | "kind">): string {
  const base = SHORT[s.system] ?? s.system;
  return s.kind === "model" ? `${base} без поиска` : base;
}

/** Доля в процентах. null = «вывода нет», а не 0%. */
export function pct(v: number | null): string {
  return v === null ? "вывода нет" : `${Math.round(v * 100)}%`;
}

/** Почему у замера нет доли: одной фразой. */
export function noteText(r: Pick<AiRunRow, "conclusion" | "note" | "general_answered" | "general_total">): string | null {
  if (r.conclusion) return null;
  if (r.note === "limit") return "Замер остановлен лимитом расходов.";
  if (r.note === "small_sample") return `Ответов ${r.general_answered} из ${r.general_total}: для вывода нужно не меньше трех четвертей.`;
  return "Замер не завершен.";
}

/** Значок ответа на вопрос: упоминает, нет, нет ответа. «Нет ответа» и оборванный ответ без находки не равны «не упоминает». */
export function flagText(a: Pick<AiAnswerFlags, "status" | "mentioned" | "linked">): { label: string; tone?: "ok" } {
  if (a.mentioned === true) return { label: a.linked ? "упоминает, ссылка на сайт" : "упоминает", tone: "ok" };
  if (a.mentioned === false) return { label: "не упоминает" };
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
