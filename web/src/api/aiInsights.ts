/**
 * Где появиться, чтобы нейросети назвали клиента (Issue #2063): на какие сайты ссылаются ответы и где названы конкуренты,
 * а клиента нет. Сервер: app/echo_api/ai_insights.py, `sources` и `gaps` последнего замера. Замера нет это «нет данных».
 * Услуги клиента, их страницы и цены (Issue #2065) от замера не зависят: app/echo_api/service_pages.py.
 * Там же признак, что сайт не открывается из-за границы (Issue #2064): app/echo_api/foreign_access.py.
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

export interface ServicePage {
  name: string;
  /** Страница услуги на сайте клиента. null: не нашли. */
  page: { url: string; title: string; noindex: boolean } | null;
  /** Строка с ценой с сайта; own: она на странице услуги; sure: названа почти как услуга, иначе только похожа. */
  price: { value: string; own: boolean; sure: boolean } | null;
}
export interface ServicePages {
  /** Откуда услуги: анкета; сайт, пока списка в анкете нет; none: не знаем. */
  source: "brief" | "site" | "none";
  services: ServicePage[];
  /** Полнота списка страниц сайта. none: страниц не читали, «не нашли» говорить нельзя. */
  pages: "ok" | "partial" | "none";
  /** Чего не хватает в неполном списке. */
  why: string | null;
  /** День, когда читали цены. null: не читали или сайт почти не прочитался. */
  prices_on: string | null;
}

/** Главная не открывается у Google с такого-то дня. Подозрение, что сайт закрыт для зарубежных адресов (Issue #2064). */
export interface Abroad {
  since: string;
  /** В скольких днях замера с тех пор. */
  days: number;
  /** Когда после этого сайт открыл наш робот. null: еще не открывали. */
  opened_on: string | null;
}

export interface AiPlaces {
  /** null: сервер не ответил, остальной экран от этого не зависит. */
  services: ServicePages | null;
  /** null: признаков нет или проверить не по чему. */
  abroad: Abroad | null;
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

function servicePages(raw: unknown): ServicePages {
  const s = obj(raw);
  return {
    source: s.source === "brief" || s.source === "site" ? s.source : "none",
    pages: s.pages === "ok" || s.pages === "partial" ? s.pages : "none",
    why: typeof s.why === "string" ? s.why : null,
    prices_on: typeof s.prices_on === "string" ? s.prices_on : null,
    services: objs(s.services).map((r) => {
      const at = r.page === null ? null : obj(r.page), price = r.price === null ? null : obj(r.price);
      return {
        name: text(r.name),
        page: at && page(at.url) ? { url: at.url, title: text(at.title), noindex: at.noindex === true } : null,
        price: price && { value: text(price.value), own: price.own === true, sure: price.sure === true },
      };
    }),
  };
}

function abroadOf(raw: unknown): Abroad | null {
  if (raw === null || raw === undefined) return null;
  const a = obj(raw);
  return { since: text(a.since), days: count(a.days), opened_on: typeof a.opened_on === "string" ? a.opened_on : null };
}

export function normalizeAiPlaces(sources: unknown, gaps: unknown, services: unknown): AiPlaces {
  const s = obj(sources), g = obj(gaps);
  return {
    services: services === null ? null : servicePages(services),
    abroad: services === null ? null : abroadOf(obj(services).abroad),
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
