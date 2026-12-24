import type { PageMergeBatch, PageMergeItem, PageMergeRow, PageMergeState } from "./types";

/** Объединение страниц в демо. Сервер не вызывается. */
const SITE = "https://example.ru/blog/";
const at = "2026-12-23T09:00:00+00:00";

export const demoMerge = (over: Partial<PageMergeItem> = {}): PageMergeItem => ({
  id: "m1", batch: "b1", url: `${SITE}kuhni-kratko/`, title: "Кухни коротко", target: `${SITE}kak-vybrat-kuhnyu/`, target_title: "Как выбрать кухню", section: null, has_section: false,
  status: "verified", error: null, info: null, preview_sha: "a".repeat(64), expires_at: "2026-12-26T09:00:00+00:00", approved_at: at, verified_at: at, can_rollback: true, ...over,
});
export const demoMergeBatch = (over: Partial<PageMergeBatch> = {}): PageMergeBatch => ({ id: "b1", kind: "merge", status: "verified", error: null, count: 1, pr_url: "https://github.com/example/site/pull/20", created_at: at, merged_at: at, checked_at: at, ...over });
export const demoPageMerge = (over: Partial<PageMergeState> = {}): PageMergeState => ({
  available: true, reason: null, enabled: true, version: "2026-12-23.1", repo: "example/site", site_url: "https://example.ru", paused: null,
  limits: { rows: 10, open: 300, batch: 20, per_day: 40, section_max: 6000 }, items: [demoMerge()], batches: [demoMergeBatch()], ...over,
});

/** Состояние демо и действия над ним. */
export function demoPageMergeApi(connected: () => boolean, enabled = false) {
  let s = demoPageMerge({ enabled });
  const view = () => (connected() ? s : demoPageMerge({ available: false, reason: "no_access", enabled: false, repo: null, site_url: null, items: [], batches: [] }));
  const change = (ids: string[], over: Partial<PageMergeItem>) => { s = { ...s, items: s.items.map((i) => (ids.includes(i.id) ? { ...i, info: null, ...over } : i)) }; return view(); };
  return {
    getPageMerge: async () => view(),
    setPageMergePermission: async (enabled: boolean) => { s = { ...s, enabled }; return view(); },
    proposePageMerge: async (rows: PageMergeRow[]) => {
      const results = rows.map((r) => ({ url: r.url, error: r.url.startsWith(SITE) && r.url.length > SITE.length ? null : "not_in_format" }));
      const items = rows.filter((_, n) => !results[n].error).map((r, n) => demoMerge({
        id: `m${s.items.length + n + 1}`, batch: null, url: r.url, title: "Короткая статья", target: r.target, target_title: r.target && "Сильная страница", section: r.section, has_section: !!r.section,
        status: "proposed", info: { words: 420, heads: ["Что это", "Кому подойдет"], visited: false, old_redirects: r.target ? null : "no" }, approved_at: null, verified_at: null, can_rollback: false,
      }));
      s = { ...s, items: [...items, ...s.items] };
      return { state: view(), results };
    },
    approvePageMerge: async (items: { id: string }[]) => change(items.map((i) => i.id), { status: "queued" }),
    actPageMerge: async (kind: "reject" | "rollback", ids: string[]) => change(ids, kind === "reject" ? { status: "rejected" } : { status: "rolled_back", can_rollback: false }),
    nudgePageMerge: async () => view(),
  };
}
