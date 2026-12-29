/**
 * Где появиться, чтобы нейросети назвали клиента (Issue #2063): на какие сайты ссылаются ответы и где названы конкуренты,
 * а клиента нет. Сервер: app/echo_api/ai_insights.py, `sources` и `gaps` последнего замера. Замера нет это «нет данных».
 */
import { ApiRequestError } from "./types";

export interface AiAsked { system: string; kind: "search" | "model"; measured_on: string }
export interface AiSite {
  /** Домен; у портала еще раздел или поддомен: `yandex.ru/maps`, `market.yandex.ru`. */
  domain: string;
  /** own: сайт клиента; competitor: из списка конкурентов; other: любой другой, в том числе неразобранный. */
  owner: "own" | "competitor" | "other";
  competitor: string | null;
  /** В скольких ответах есть ссылка на этот сайт. */
  answers: number;
  /** Страницы сайта из ответов, самые частые первыми. */
  pages: string[];
}
export interface AiGap { question: string; system: string; kind: "search" | "model"; competitors: string[] }

export interface AiPlaces {
  /** Вопросы клиента утверждены; нет: спрашивать нейросети было не о чем. */
  approved: boolean;
  /** Последний замер каждой нейросети по нынешним вопросам. Пусто: полных ответов на них нет, прежние замеры могли быть. */
  asked: AiAsked[];
  /** Полных ответов на вопросы о теме клиента. */
  answers: number;
  /** Из них со ссылкой на сайт клиента. */
  own: number;
  /** Самые частые, не больше 50; сколько всего: `total`. */
  sites: AiSite[];
  total: number;
  /** Сколько конкурентов в списке клиента. Ноль: сравнить не с кем. */
  rivals: number;
  gaps: AiGap[];
}

type Obj = Record<string, unknown>;
const bad = () => new ApiRequestError("bad_response", 502);
const obj = (v: unknown): Obj => {
  if (!v || typeof v !== "object" || Array.isArray(v)) throw bad();
  return v as Obj;
};
const objs = (v: unknown): Obj[] => {
  if (!Array.isArray(v)) throw bad();
  return v.map(obj);
};
const text = (v: unknown): string => {
  if (typeof v !== "string" || !v) throw bad();
  return v;
};
const count = (v: unknown): number => {
  if (typeof v !== "number" || !Number.isInteger(v) || v < 0) throw bad();
  return v;
};
const kind = (v: unknown) => (v === "model" ? "model" as const : "search" as const);
/** Ссылка из ответа нейросети: открываем только обычный адрес. Обратную косую черту браузер читает как «/». */
const page = (v: unknown): v is string => {
  if (typeof v !== "string" || !/^https?:\/\/[^\s\\]+$/i.test(v)) return false;
  try { return new URL(v).hostname !== ""; } catch { return false; }
};

export function normalizeAiPlaces(sources: unknown, gaps: unknown): AiPlaces {
  const s = obj(sources), g = obj(gaps);
  return {
    approved: s.panel_version !== null,
    asked: objs(s.runs).map((r) => ({ system: text(r.system), kind: kind(r.kind), measured_on: text(r.measured_on) })),
    answers: count(s.ok_answers),
    own: count(obj(obj(s.by_class).own).answers),
    sites: objs(s.domains).map((d) => ({
      domain: text(d.domain),
      owner: d.class === "own" || d.class === "competitor" ? d.class : "other",
      competitor: typeof d.competitor === "string" && d.competitor ? d.competitor : null,
      answers: count(d.answers),
      pages: objs(d.examples).map((e) => e.url).filter(page),
    })),
    total: count(s.total_domains),
    rivals: count(g.competitors_listed),
    gaps: objs(g.items).map((i) => ({ question: text(i.question), system: text(i.system), kind: kind(i.kind), competitors: objs(i.competitors).map((c) => text(c.label)) })),
  };
}
