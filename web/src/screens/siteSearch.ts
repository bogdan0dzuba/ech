import type { Me, Project } from "../api/types";
import { decodeHost } from "../domain";

/** Имя сайта для подсказки о дубле совпадает с проверкой сервера: без www, пути и протокола. */
export function siteHost(value: string): string | null {
  const raw = value.trim();
  if (!raw) return null;
  try {
    const url = new URL(raw.includes("://") ? raw : `https://${raw}`);
    if (url.protocol !== "https:" && url.protocol !== "http:") return null;
    return url.hostname.toLowerCase().replace(/^www\./, "") || null;
  } catch {
    return null;
  }
}

/** Поиск появляется, когда список уже не охватить взглядом. */
export const SEARCH_FROM = 6;

/** Сайт находится по домену буквами и по названию проекта. */
export function siteMatches(p: Project, query: string): boolean {
  const q = query.trim().toLowerCase();
  const host = p.site_url ? siteHost(p.site_url) : null;
  // вставленный из браузера адрес целиком тоже находит сайт
  const asked = q.includes("/") || q.startsWith("www.") ? siteHost(q) ?? q : q;
  return !q || [p.name, host, host && decodeHost(host)].some((v) => v?.toLowerCase().includes(asked));
}

/**
 * Проект, который создался сотруднику при входе и остался без адреса: сайта и тарифа в нем нет, в списках он лишний (Issue #1206).
 * У клиента такой проект это его будущий сайт, он остается.
 */
export function emptyOwn(me: Me, p: Project): boolean {
  return me.platform_role !== "client" && p.role === "owner" && !p.site_url && !p.team_shared && !p.has_package && (!p.promotion || p.promotion === "setup");
}
