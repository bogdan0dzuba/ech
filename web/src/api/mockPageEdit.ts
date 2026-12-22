import { ApiRequestError, type PageEditItem, type PageEditPage, type PageEditState } from "./types";

/** Правка страниц в демо: сайт в репозитории, одна правка уже на сайте. Сервер не вызывается. */
const SITE = "https://example.ru/blog/";
const at = "2026-12-20T09:00:00+00:00";

export const demoEdit = (over: Partial<PageEditItem> = {}): PageEditItem => ({
  id: "e1", kind: "edit", url: `${SITE}kak-vybrat-kuhnyu/`, status: "verified", error: null, before_title: "Кухни", after_title: "Как выбрать кухню: таблица размеров",
  before_description: "Статья о кухнях", after_description: "Размеры шкафов и техники на одном листе", preview_sha: "a".repeat(64), pr_url: "https://github.com/example/site/pull/12",
  created_at: at, expires_at: "2026-12-23T09:00:00+00:00", approved_at: at, merged_at: at, verified_at: at, checked_at: at,
  can_approve: false, can_reject: false, can_check: false, can_rollback: true, ...over,
});

export const demoPageEdit = (over: Partial<PageEditState> = {}): PageEditState => ({
  available: true, reason: null, enabled: true, version: "2026-12-22.1", url_pattern: `${SITE}{slug}/`,
  limits: { per_day: 10, title_max: 200, description_max: 500 }, edits: [demoEdit()], ...over,
});

export function demoReadPage(url: string): PageEditPage {
  if (!url.startsWith(SITE) || url.length <= SITE.length) throw new ApiRequestError("not_in_format", 422);
  return { url, file_sha: "b".repeat(40), title: "Фасады", page_title: "Фасады | Пример", description: "Виды фасадов", description_editable: true };
}

/** Состояние демо и действия над ним. */
export function demoPageEditApi(connected: () => boolean) {
  let s = demoPageEdit({ enabled: false });
  const view = () => (connected() ? s : demoPageEdit({ available: false, reason: "no_access", enabled: false, edits: [], url_pattern: null }));
  const change = (id: string, over: Partial<PageEditItem>) => { s = { ...s, edits: s.edits.map((e) => (e.id === id ? { ...e, can_approve: false, can_reject: false, ...over } : e)) }; return view(); };
  return {
    getPageEdit: async () => view(),
    setPageEditPermission: async (enabled: boolean) => { s = { ...s, enabled }; return view(); },
    readPageForEdit: async (url: string) => demoReadPage(url),
    proposePageEdit: async (i: { url: string; title: string | null; description: string | null }) => {
      const was = demoReadPage(i.url);
      s = { ...s, edits: [demoEdit({ id: `e${s.edits.length + 1}`, url: i.url, status: "proposed", before_title: was.title, after_title: i.title ?? was.title, before_description: was.description, after_description: i.description ?? was.description, pr_url: null, can_approve: true, can_reject: true, can_rollback: false }), ...s.edits] };
      return view();
    },
    approvePageEdit: async (id: string) => change(id, { status: "merged", pr_url: "https://github.com/example/site/pull/13", can_check: true, can_rollback: true }),
    actPageEdit: async (id: string, kind: "reject" | "rollback" | "check") => change(id, kind === "reject" ? { status: "rejected" } : kind === "check" ? { status: "verified", can_check: false } : { status: "rolled_back", can_rollback: false, can_check: false }),
  };
}
