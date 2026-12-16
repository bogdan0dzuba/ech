// Последний ответ поиска счетчиков, сайтов и ресурсов (Яндекс: POST /api/connections/yandex/discover, Google: .../google/discover).
// Сервер пускает один поиск в 15 секунд на клиента (429 rate_limited). Мастер подключения при каждом открытии шага искал заново,
// и повторное открытие (обновление страницы, «Назад», возврат от Google) вместо найденного показывало сбой (Issue #576).
// Теперь ответ помнится в этой вкладке (sessionStorage, закрывается вместе с вкладкой, при выходе стирается): свежий (до 15 секунд)
// показываем без запроса, более старый показываем с подсказкой, если сервер ответил 429. Явное «Повторить поиск» всегда идет на сервер.
// В ответе нет токенов и секретов: названия счетчиков, адреса сайтов и ресурсов (то, что клиент и так видит в кабинете).

import type { DiscoverResponse, GoogleDiscoverResponse, Site } from "./api/types";

/** Столько секунд сервер не пускает новый поиск (connections.DISCOVER_INTERVAL). */
export const DISCOVER_FRESH_MS = 15_000;
/** Дольше этого прежний ответ уже не показываем как «прежний»: данные могли заметно устареть. */
const KEEP_MS = 30 * 60 * 1000;
const PREFIX = "echo.discover:";

export type DiscoverKind = "yandex" | "google";
interface Entry {
  at: number;
  data: unknown;
}

const memory = new Map<string, Entry>();

function storage(): Storage | null {
  try {
    return sessionStorage;
  } catch {
    return null;
  }
}

/** Ответ из памяти или вкладки. fresh: моложе интервала сервера, запрос не нужен. Нет ответа или он не той формы: null. */
export function getDiscover<T>(kind: DiscoverKind, key: string, valid: (x: unknown) => boolean, nowMs: number = Date.now()): { data: T; fresh: boolean } | null {
  const full = `${PREFIX}${kind}:${key}`;
  let entry = memory.get(full);
  if (!entry) {
    try {
      const raw = storage()?.getItem(full);
      if (raw) {
        const v = JSON.parse(raw) as Partial<Entry>;
        if (typeof v.at === "number") entry = { at: v.at, data: v.data };
      }
    } catch {
      entry = undefined;
    }
  }
  if (!entry || nowMs < entry.at || nowMs - entry.at > KEEP_MS || !valid(entry.data)) return null;
  return { data: entry.data as T, fresh: nowMs - entry.at < DISCOVER_FRESH_MS };
}

export function putDiscover(kind: DiscoverKind, key: string, data: unknown, nowMs: number = Date.now()): void {
  const full = `${PREFIX}${kind}:${key}`;
  const entry: Entry = { at: nowMs, data };
  memory.set(full, entry);
  try {
    storage()?.setItem(full, JSON.stringify(entry));
  } catch {
    // нет места или хранилище закрыто: остается память страницы
  }
}

/** Выход, истекшая сессия и тесты: забыть все прежние ответы. */
export function clearDiscoverCache(): void {
  memory.clear();
  try {
    const s = storage();
    if (!s) return;
    for (const k of Object.keys(s)) if (k.startsWith(PREFIX)) s.removeItem(k);
  } catch {
    // ничего
  }
}

const isObj = (x: unknown): x is Record<string, unknown> => typeof x === "object" && x !== null;
export const isYandexDiscover = (x: unknown): boolean => isObj(x) && isObj(x.metrika) && isObj(x.webmaster);
export const isGoogleDiscover = (x: unknown): boolean => isObj(x) && isObj(x.search_console) && isObj(x.analytics);

/**
 * Отметка «выбрано» хранится в самом ответе поиска и устаревает после сохранения выбора. Пересчитываем ее по сайту проекта,
 * как это сделал бы сервер.
 */
export function withSelected(data: DiscoverResponse, site: Site | null): DiscoverResponse {
  const counter = site?.metrika_counter_id != null ? String(site.metrika_counter_id) : null;
  const host = site?.webmaster_host_id ?? null;
  return {
    metrika: data.metrika.items.length
      ? { ...data.metrika, items: data.metrika.items.map((c) => ({ ...c, selected: counter !== null && c.id === counter })) }
      : data.metrika,
    webmaster: data.webmaster.items.length
      ? { ...data.webmaster, items: data.webmaster.items.map((h) => ({ ...h, selected: host !== null && h.id === host })) }
      : data.webmaster,
  } as DiscoverResponse;
}

/** То же для Google: выбранные сайт Search Console и ресурс GA4 берем из сайта проекта. */
export function withSelectedGoogle(data: GoogleDiscoverResponse, site: Site | null): GoogleDiscoverResponse {
  const gsc = site?.gsc_site_url ?? null;
  const ga4 = site?.ga4_property_id != null ? String(site.ga4_property_id) : null;
  return {
    search_console: data.search_console.items.length
      ? { ...data.search_console, items: data.search_console.items.map((x) => ({ ...x, selected: gsc !== null && x.site_url === gsc })) }
      : data.search_console,
    analytics: data.analytics.items.length
      ? { ...data.analytics, items: data.analytics.items.map((x) => ({ ...x, selected: ga4 !== null && x.property_id === ga4 })) }
      : data.analytics,
  } as GoogleDiscoverResponse;
}
