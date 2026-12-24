import { ApiRequestError, type PageEditItem, type PageEditPage, type PageEditState, type PageLinkOptions } from "./types";

/** Правка страниц в демо: сайт в репозитории, одна правка уже на сайте. Сервер не вызывается. */
const SITE = "https://example.ru/blog/";
const at = "2026-12-20T09:00:00+00:00";

export const demoEdit = (over: Partial<PageEditItem> = {}): PageEditItem => ({
  id: "e1", kind: "edit", url: `${SITE}kak-vybrat-kuhnyu/`, status: "verified", error: null, before_title: "Кухни", after_title: "Как выбрать кухню: таблица размеров", search_title: false, other_titles: [],
  before_description: "Статья о кухнях", after_description: "Размеры шкафов и техники на одном листе", link: null, preview_sha: "a".repeat(64), pr_url: "https://github.com/example/site/pull/12",
  created_at: at, expires_at: "2026-12-23T09:00:00+00:00", approved_at: at, merged_at: at, verified_at: at, checked_at: at,
  can_approve: false, can_reject: false, can_check: false, can_rollback: true, ...over,
});

export const demoPageEdit = (over: Partial<PageEditState> = {}): PageEditState => ({
  available: true, reason: null, enabled: true, staff: over.enabled !== false, renew: false, version: "2026-12-23.1", repo: "example/site", site_url: "https://example.ru", url_pattern: `${SITE}{slug}/`,
  limits: { per_day: 10, title_max: 200, description_max: 500 }, edits: [demoEdit()], ...over,
});

export function demoReadPage(url: string): PageEditPage {
  if (!url.startsWith(SITE) || url.length <= SITE.length) throw new ApiRequestError("not_in_format", 422);
  return { url, file_sha: "b".repeat(40), title: "Фасады", page_title: "Фасады | Пример", description: "Виды фасадов", description_editable: true, search_title: false, other_titles: [] };
}

export const demoLinks = (url: string, source: string | null): PageLinkOptions => ({
  url, title: "Фасады для кухни",
  sources: [{
    url: source ?? `${SITE}kak-vybrat-kuhnyu/`, title: "Как выбрать кухню", file_sha: "c".repeat(40),
    places: [
      { mode: "wrap", at: 120, text: "фасады для кухни", before: "Сначала выберите ", after: ", потом столешницу." },
      { mode: "line", at: 300, text: "Фасады для кухни", before: "Размеры техники указаны в таблице.", after: "" },
    ],
  }],
});

/** Состояние демо и действия над ним. */
export function demoPageEditApi(connected: () => boolean, enabled = false) {
  let s = demoPageEdit({ enabled });
  const view = () => (connected() ? s : demoPageEdit({ available: false, reason: "no_access", enabled: false, edits: [], repo: null, site_url: null, url_pattern: null }));
  const change = (id: string, over: Partial<PageEditItem>) => { s = { ...s, edits: s.edits.map((e) => (e.id === id ? { ...e, can_approve: false, can_reject: false, ...over } : e)) }; return view(); };
  const linkFrom = (source: string, url: string, mode: "wrap" | "line", text: string) => {
    const was = demoReadPage(source), place = demoLinks(url, source).sources[0].places.find((p) => p.mode === mode);
    s = { ...s, edits: [demoEdit({ id: `e${s.edits.length + 1}`, url: source, status: "proposed", before_title: was.title, after_title: was.title, before_description: null, after_description: null, link: { url, title: "Фасады для кухни", mode, text, before: place?.before ?? "", after: place?.after ?? "" }, pr_url: null, can_approve: true, can_reject: true, can_rollback: false }), ...s.edits] };
    return view();
  };
  return {
    getPageEdit: async () => view(),
    setPageEditPermission: async (enabled: boolean) => { s = { ...s, enabled, staff: enabled }; return view(); },
    readPageForEdit: async (url: string) => demoReadPage(url),
    proposePageEdit: async (i: { url: string; title: string | null; description: string | null }) => {
      const was = demoReadPage(i.url);
      s = { ...s, edits: [demoEdit({ id: `e${s.edits.length + 1}`, url: i.url, status: "proposed", before_title: was.title, after_title: i.title ?? was.title, before_description: was.description, after_description: i.description ?? was.description, pr_url: null, can_approve: true, can_reject: true, can_rollback: false }), ...s.edits] };
      return view();
    },
    findPageLinks: async (url: string, source: string | null) => demoLinks(url, source),
    proposePageLink: async (i: { url: string; source: string; mode: "wrap" | "line"; text: string; at: number }) => linkFrom(i.source, i.url, i.mode, i.text),
    autoPageLink: async (url: string) => linkFrom(`${SITE}sovet-${s.edits.length + 1}/`, url, "wrap", "фасады для кухни"),
    approvePageLinks: async (items: { id: string }[]) => { items.forEach((i, n) => change(i.id, n < 3 ? { status: "opening", can_check: true } : { status: "queued", can_reject: true })); return view(); },
    approvePageEdit: async (id: string) => change(id, { status: "merged", pr_url: "https://github.com/example/site/pull/13", can_check: true, can_rollback: true }),
    actPageEdit: async (id: string, kind: "reject" | "rollback" | "check") => change(id, kind === "reject" ? { status: "rejected" } : kind === "check" ? { status: "verified", can_check: false } : { status: "rolled_back", can_rollback: false, can_check: false }),
  };
}
