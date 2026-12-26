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

const plain = (text: string) => text.toLowerCase().replaceAll("\u0451", "\u0435");

/** Сайт находится по домену буквами, названию проекта и имени того, кто ведет (`lead`). Слова можно сочетать: «окна Анна». */
export function siteMatches(p: Project, query: string, lead = ""): boolean {
  const host = p.site_url ? siteHost(p.site_url) : null;
  const text = plain([p.name, host, host && decodeHost(host), lead].filter(Boolean).join("\n"));
  return plain(query).split(/\s+/).filter(Boolean).every((word) => {
    // вставленный из браузера адрес целиком тоже находит сайт
    const asked = word.includes("/") || word.startsWith("www.") ? siteHost(word) ?? word : word;
    return text.includes(asked);
  });
}

/** Кто ведет сайт: другой сотрудник или сам человек. Пусто: наш сайт, участие в чужом проекте, клиент без сотрудника. */
export const siteLead = (me: Me, p: Project): string => p.lead ?? (p.role === "owner" && !p.team_shared && !p.internal ? me.user.display_name : "");

export type SiteOrder = "name" | "lead" | "domain";
export interface SiteGroup { title: string; items: Project[] }

/** Список сотрудника: наш сайт, клиенты, тестовые. Внутри группы порядок на выбор, без ведущего в конце. */
export function siteGroups(me: Me, projects: Project[], order: SiteOrder): SiteGroup[] {
  const key = (p: Project) => order === "name" ? p.name : order === "lead" ? siteLead(me, p) : p.site_url ? decodeHost(siteHost(p.site_url) ?? "") : "";
  const sorted = (items: Project[]) => [...items].sort((a, b) => Number(!key(a)) - Number(!key(b)) || key(a).localeCompare(key(b), "ru", { numeric: true }) || a.name.localeCompare(b.name, "ru", { numeric: true }));
  const test = (p: Project) => Boolean(p.test || p.hidden);
  const ours = (p: Project) => !test(p) && Boolean(p.team_shared || p.internal);
  return [
    { title: "Наш сайт", items: sorted(projects.filter(ours)) },
    { title: "Клиенты", items: sorted(projects.filter((p) => !test(p) && !ours(p))) },
    { title: "Тестовые сайты", items: sorted(projects.filter(test)) },
  ].filter((g) => g.items.length > 0);
}

/**
 * Проект, который создался сотруднику при входе и остался без адреса: сайта и тарифа в нем нет, в списках он лишний (Issue #1206).
 * У клиента такой проект это его будущий сайт, он остается.
 */
export function emptyOwn(me: Me, p: Project): boolean {
  return me.platform_role !== "client" && p.role === "owner" && !p.site_url && !p.team_shared && !p.has_package && (!p.promotion || p.promotion === "setup");
}
