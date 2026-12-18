// Правила улучшения статей (Issue #859): карточки редактора на вымышленных примерах, только админка.
// Нет данных остается null (не ноль). Неизвестное поле основания показывается как есть, без расчетов на клиенте.
import { ApiRequestError } from "./types";

export type CardStatus =
  | "recommendation"
  | "technical"
  | "keep"
  | "observe"
  | "no_data"
  | "out_of_scope";
export interface CardCode {
  code: string;
  text: string;
}
export interface CardSearchSide {
  from: string;
  to: string;
  impressions: number | null;
  clicks: number | null;
  ctr: number | null;
  position: number | null;
}
export interface CardSearch {
  system: string;
  state: "ok" | "no_data" | "error";
  reason_text: string | null;
  before: CardSearchSide | null;
  after: CardSearchSide | null;
}
export interface CardGoals {
  state: "ok" | "no_data" | "error";
  reason_text: string | null;
  entries_from_search: number | null;
  goal_visits: number | null;
  goal_reaches: number | null;
  accepted: number | null;
  goal_visits_per_entry: number | null;
  note: string;
}
export interface CardReading {
  state: "ok" | "no_data" | "error";
  reason_text: string | null;
  views: number | null;
  full_scroll: number | null;
  full_read: number | null;
  scroll_of_views: number | null;
  read_of_views: number | null;
  read_of_scrolled: number | null;
  seconds_per_view: number | null;
}
export interface ArticleCard {
  rules_version: number;
  subject: string;
  status: CardStatus;
  status_text: string;
  situation: string | null;
  situation_text: string | null;
  reason: CardCode | null;
  action: CardCode | null;
  competing: CardCode | null;
  basis: Record<string, unknown>[];
  unchanged: string[];
  evaluate: { text: string } | null;
  limitations: CardCode[];
  signals: {
    search: CardSearch[];
    goals: CardGoals;
    reading: CardReading;
  } | null;
}
export interface ArticleCardExample {
  key: string;
  title: string;
  card: ArticleCard;
}
export interface ArticleOpportunityExamples {
  synthetic: boolean;
  rules_version: number;
  thresholds: Record<string, number>;
  examples: ArticleCardExample[];
}

const STATUSES: CardStatus[] = [
  "recommendation",
  "technical",
  "keep",
  "observe",
  "no_data",
  "out_of_scope",
];
const bad = () => new ApiRequestError("bad_response", 502);
const obj = (raw: unknown): Record<string, unknown> => {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw bad();
  return raw as Record<string, unknown>;
};
const isObj = (v: unknown): v is Record<string, unknown> =>
  !!v && typeof v === "object" && !Array.isArray(v);
const str = (v: unknown): string => (typeof v === "string" ? v : "");
const strOrNull = (v: unknown): string | null =>
  typeof v === "string" ? v : null;
const num = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;
const code = (v: unknown): CardCode | null =>
  isObj(v) && typeof v.code === "string"
    ? { code: v.code, text: str(v.text) }
    : null;

function side(v: unknown): CardSearchSide | null {
  if (!isObj(v)) return null;
  return {
    from: str(v.from),
    to: str(v.to),
    impressions: num(v.impressions),
    clicks: num(v.clicks),
    ctr: num(v.ctr),
    position: num(v.position),
  };
}

function signals(v: unknown): ArticleCard["signals"] {
  if (!isObj(v)) return null;
  const g = isObj(v.goals) ? v.goals : {};
  const r = isObj(v.reading) ? v.reading : {};
  return {
    search: (Array.isArray(v.search) ? v.search : [])
      .filter(isObj)
      .map((s) => ({
        system: str(s.system),
        state:
          s.state === "ok" ? "ok" : s.state === "error" ? "error" : "no_data",
        reason_text: strOrNull(s.reason_text),
        before: side(s.before),
        after: side(s.after),
      })),
    goals: {
      state:
        g.state === "ok" ? "ok" : g.state === "error" ? "error" : "no_data",
      reason_text: strOrNull(g.reason_text),
      entries_from_search: num(g.entries_from_search),
      goal_visits: num(g.goal_visits),
      goal_reaches: num(g.goal_reaches),
      accepted: num(g.accepted),
      goal_visits_per_entry: num(g.goal_visits_per_entry),
      note: str(g.note),
    },
    reading: {
      state:
        r.state === "ok" ? "ok" : r.state === "error" ? "error" : "no_data",
      reason_text: strOrNull(r.reason_text),
      views: num(r.views),
      full_scroll: num(r.full_scroll),
      full_read: num(r.full_read),
      scroll_of_views: num(r.scroll_of_views),
      read_of_views: num(r.read_of_views),
      read_of_scrolled: num(r.read_of_scrolled),
      seconds_per_view: num(r.seconds_per_view),
    },
  };
}

export function normalizeArticleCard(raw: unknown): ArticleCard {
  const c = obj(raw);
  const status = STATUSES.find((s) => s === c.status);
  if (!status) throw bad();
  return {
    rules_version: num(c.rules_version) ?? 0,
    subject: str(c.subject),
    status,
    status_text: str(c.status_text),
    situation: strOrNull(c.situation),
    situation_text: strOrNull(c.situation_text),
    reason: code(c.reason),
    action: code(c.action),
    competing: code(c.competing),
    basis: (Array.isArray(c.basis) ? c.basis : []).filter(isObj),
    unchanged: (Array.isArray(c.unchanged) ? c.unchanged : []).filter(
      (x): x is string => typeof x === "string",
    ),
    evaluate: isObj(c.evaluate) ? { text: str(c.evaluate.text) } : null,
    limitations: (Array.isArray(c.limitations) ? c.limitations : [])
      .map(code)
      .filter((x): x is CardCode => x !== null),
    signals: signals(c.signals),
  };
}

export function normalizeArticleOpportunityExamples(
  raw: unknown,
): ArticleOpportunityExamples {
  const r = obj(raw);
  if (!Array.isArray(r.examples)) throw bad();
  const thresholds: Record<string, number> = {};
  if (isObj(r.thresholds))
    for (const [k, v] of Object.entries(r.thresholds))
      if (num(v) !== null) thresholds[k] = v as number;
  return {
    synthetic: r.synthetic === true,
    rules_version: num(r.rules_version) ?? 0,
    thresholds,
    examples: r.examples.filter(isObj).map((e) => ({
      key: str(e.key),
      title: str(e.title),
      card: normalizeArticleCard(e.card),
    })),
  };
}

/** Демо-ответ (кабинет без сервера): две карточки в том виде, как их отдает сервер. Числа вымышленные. */
export const DEMO_ARTICLE_EXAMPLES: ArticleOpportunityExamples = {
  synthetic: true,
  rules_version: 1,
  thresholds: { READ_LOW: 15, READ_GOOD: 30, CTR_MIN_IMPRESSIONS: 200 },
  examples: [
    {
      key: "ctr_drop",
      title: "Доля кликов упала при той же позиции (Яндекс)",
      card: {
        rules_version: 1,
        subject: "example-ctr",
        status: "recommendation",
        status_text: "Одна правка",
        situation: "ctr_drop",
        situation_text: "Снижается доля кликов при той же позиции",
        reason: null,
        action: {
          code: "retitle",
          text: "Уточнить заголовок по уже проверенному содержанию статьи: адрес и текст не меняются",
        },
        competing: {
          code: "ctr_drop",
          text: "Мог измениться состав запросов или вид выдачи",
        },
        basis: [
          {
            system: "yandex",
            kind: "ctr_gap",
            gap_clicks: 70,
            gap_conservative: 48.2,
          },
        ],
        unchanged: ["адрес страницы", "текст статьи"],
        evaluate: {
          text: "Зафиксировать отдельное исходное окно, контрольную страницу и дату правки",
        },
        limitations: [
          {
            code: "no_segments",
            text: "разбивки по устройствам нет: поправки на состав аудитории нет",
          },
        ],
        signals: {
          search: [
            {
              system: "yandex",
              state: "ok",
              reason_text: null,
              before: {
                from: "2026-10-01",
                to: "2026-10-28",
                impressions: 1000,
                clicks: 100,
                ctr: 10,
                position: 3,
              },
              after: {
                from: "2026-10-29",
                to: "2026-11-25",
                impressions: 1000,
                clicks: 30,
                ctr: 3,
                position: 3,
              },
            },
          ],
          goals: {
            state: "no_data",
            reason_text: "источник еще не собирается",
            entries_from_search: null,
            goal_visits: null,
            goal_reaches: null,
            accepted: null,
            goal_visits_per_entry: null,
            note: "срабатывания целей и визиты с целью не равны принятым заявкам",
          },
          reading: {
            state: "no_data",
            reason_text: "источник еще не собирается",
            views: null,
            full_scroll: null,
            full_read: null,
            scroll_of_views: null,
            read_of_views: null,
            read_of_scrolled: null,
            seconds_per_view: null,
          },
        },
      },
    },
    {
      key: "quick_answer",
      title: "Короткая статья сразу отвечает",
      card: {
        rules_version: 1,
        subject: "example-quick",
        status: "keep",
        status_text: "Оставить как есть",
        situation: "quick_answer",
        situation_text: "Короткая статья сразу отвечает",
        reason: {
          code: "quick_answer_ok",
          text: "статья сразу дает ответ: редкое дочтение и малое время задачи не создают",
        },
        action: null,
        competing: null,
        basis: [{ kind: "reading", views: 500, read_of_views: 8 }],
        unchanged: [],
        evaluate: null,
        limitations: [],
        signals: {
          search: [],
          goals: {
            state: "no_data",
            reason_text: "источник еще не собирается",
            entries_from_search: null,
            goal_visits: null,
            goal_reaches: null,
            accepted: null,
            goal_visits_per_entry: null,
            note: "срабатывания целей и визиты с целью не равны принятым заявкам",
          },
          reading: {
            state: "ok",
            reason_text: null,
            views: 500,
            full_scroll: 120,
            full_read: 40,
            scroll_of_views: 24,
            read_of_views: 8,
            read_of_scrolled: 33.3,
            seconds_per_view: 18,
          },
        },
      },
    },
  ],
};
