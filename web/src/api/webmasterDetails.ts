/**
 * Подробности Яндекс Вебмастера клиента для админки (Issue #973): GET /api/admin/clients/{id}/webmaster-details.
 * Формат сервера: app/echo_api/wm_details.py. Нет строки снимка это «нет данных», а не ноль и не пустой список.
 */
import { ApiRequestError } from "./types";

export interface WmProblem { code: string; severity: string | null; state: string; title: string; text: string }
export interface WmPage {
  url: string;
  title: string | null;
  event_date: string | null;
  event: string;
  bad_http_status: number | null;
  target_url: string | null;
  reason: { title: string; text: string; may_be_intentional: boolean } | null;
}
export interface WmLink { source_url: string | null; destination_url: string; discovery_date: string | null }

export interface WmKind<T> {
  /** no_data: снимка нет вовсе; error: последняя попытка не удалась (data тогда от прежнего успеха или null). */
  status: "ok" | "error" | "no_data";
  fetched_at: string | null;
  attempted_at: string | null;
  error: string | null;
  truncated: boolean;
  stale_reason: "other_host" | "old" | null;
  data: T | null;
}

export interface WebmasterDetails {
  host_id: string | null;
  /** checked: сколько проблем Яндекс проверил; unreadable: сколько записей мы не приняли (не разобрали или чужой сайт). */
  problems: WmKind<{ items: WmProblem[]; checked: number; unreadable: number }>;
  pages: WmKind<{ rows: WmPage[]; unreadable: number }>;
  links: WmKind<{ rows: WmLink[]; unreadable: number; total_domains: number; top: { domain: string; links: number }[] }>;
  history: WmKind<{ points: { date: string; value: number }[]; unreadable: number }>;
}

const rec = (v: unknown): Record<string, unknown> => (v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {});
const list = (v: unknown): Record<string, unknown>[] => (Array.isArray(v) ? v.map(rec) : []);
const text = (v: unknown): string => (typeof v === "string" ? v : "");
const textOrNull = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
const count = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : 0);
// Повторы адреса (duplicates) сюда не входят: сама страница при этом показана.
const skipped = (items: Record<string, unknown>): number => count(rec(items.skipped).foreign) + count(rec(items.skipped).bad);

function kind<T>(raw: unknown, data: (items: Record<string, unknown>) => T): WmKind<T> {
  const r = rec(raw);
  // Неизвестный ответ не превращается в «все хорошо»: без статуса это ошибка формата.
  if (r.status !== "ok" && r.status !== "error" && r.status !== "no_data") throw new ApiRequestError("bad_response", 502);
  return {
    status: r.status,
    fetched_at: textOrNull(r.fetched_at),
    attempted_at: textOrNull(r.attempted_at),
    error: textOrNull(r.error),
    truncated: r.truncated === true,
    stale_reason: r.stale_reason === "other_host" || r.stale_reason === "old" ? r.stale_reason : null,
    data: r.items && typeof r.items === "object" ? data(rec(r.items)) : null,
  };
}

export function normalizeWebmasterDetails(raw: unknown): WebmasterDetails {
  const r = rec(raw);
  const kinds = rec(r.kinds);
  return {
    host_id: textOrNull(r.host_id),
    problems: kind(kinds.diagnostics, (i) => ({
      items: list(i.problems).map((p) => ({ code: text(p.code), severity: textOrNull(p.severity), state: text(p.state), title: text(p.title), text: text(p.text) })),
      checked: count(i.checked),
      unreadable: count(i.bad_codes) + count(i.unknown_state),
    })),
    pages: kind(kinds.events, (i) => ({
      unreadable: skipped(i),
      rows: list(i.rows).filter((p) => textOrNull(p.url)).map((p) => {
        const why = p.reason ? rec(p.reason) : null;
        return {
          url: text(p.url),
          title: textOrNull(p.title),
          event_date: textOrNull(p.event_date),
          event: text(p.event),
          bad_http_status: typeof p.bad_http_status === "number" ? p.bad_http_status : null,
          target_url: textOrNull(p.target_url),
          reason: why ? { title: text(why.title), text: text(why.text), may_be_intentional: why.may_be_intentional === true } : null,
        };
      }),
    })),
    links: kind(kinds.links_samples, (i) => {
      const domains = rec(i.domains);
      return {
        unreadable: skipped(i),
        rows: list(i.rows).filter((l) => textOrNull(l.destination_url)).map((l) => ({ source_url: textOrNull(l.source_url), destination_url: text(l.destination_url), discovery_date: textOrNull(l.discovery_date) })),
        total_domains: count(domains.total_domains),
        top: list(domains.top).map((d) => ({ domain: text(d.domain), links: count(d.links) })),
      };
    }),
    history: kind(kinds.links_history, (i) => ({
      unreadable: skipped(i),
      points: list(i.points).filter((p) => textOrNull(p.date) && typeof p.value === "number").map((p) => ({ date: text(p.date), value: count(p.value) })),
    })),
  };
}
