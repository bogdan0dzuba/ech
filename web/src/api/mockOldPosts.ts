import { ApiRequestError, type OldPostsApi, type SiteEditItem, type SiteEditState } from "./types";

/** Старые записи WordPress в демо (Issue #1590). Сервер и сайт не вызываются. */
const SITE = "https://example.ru";
const at = "2026-12-24T09:00:00+00:00";

export const demoOldEdit = (over: Partial<SiteEditItem> = {}): SiteEditItem => ({
  id: "o1", publication_id: "", old: true, auto: false, post_url: `${SITE}/kak-vybrat-kuhnyu/`, field: "title", link: null, before: "Кухни", after: "Как выбрать кухню: таблица размеров", basis: "manual",
  status: "verified", status_text: "", error: null, before_sha: "a".repeat(64), created_at: at, expires_at: "2026-12-27T09:00:00+00:00", verified_at: at,
  can_approve: false, can_reject: false, can_rollback: true, can_check: false, ...over,
});

export const demoOldPosts = (over: Partial<SiteEditState> = {}): SiteEditState => ({
  available: true, reason: null, enabled: false, site_url: SITE, note: "", limits: { per_day: 5, used_today: 1, title_max: 200, excerpt_max: 500 },
  posts: [], edits: [demoOldEdit()], journal: [], old: { open: true, enabled: true, allowed: true, auto: true }, ...over,
});

export function demoOldPostsApi(): OldPostsApi {
  let s = demoOldPosts();
  const change = (id: string, over: Partial<SiteEditItem>) => (s = { ...s, edits: s.edits.map((e) => (e.id === id ? { ...e, can_approve: false, can_reject: false, can_rollback: false, ...over } : e)) });
  return {
    getOldPosts: async () => s,
    proposeOldPost: async ({ url, field, value }) => {
      if (!url.includes("example.ru")) throw new ApiRequestError("foreign_site", 409);
      if (field === "link") {
        const line = s.edits.some((e) => e.field === "link"); // вторая ссылка в демо встает новым абзацем
        const link = { url: value.trim(), title: "Доставка и сборка", words: line ? "Доставка и сборка" : "доставка и сборка", before: line ? "Кухню собираем за день." : "В цену входят ", after: line ? "." : " кухни.", line };
        if (!link.url.includes("example.ru")) throw new ApiRequestError("target_foreign", 409);
        s = { ...s, edits: [demoOldEdit({ id: `o${s.edits.length + 1}`, post_url: url.trim(), field, link, before: line ? link.before : "В цену входят доставка и сборка кухни.", after: line ? "Читайте также: Доставка и сборка." : "В цену входят доставка и сборка кухни.", status: "proposed", verified_at: null, can_approve: true, can_reject: true, can_rollback: false }), ...s.edits] };
        return s;
      }
      if (/[<>]/.test(value)) throw new ApiRequestError("bad_value", 422);
      s = { ...s, edits: [demoOldEdit({ id: `o${s.edits.length + 1}`, post_url: url.trim(), field, before: field === "title" ? "Фасады" : "", after: value.trim(), status: "proposed", verified_at: null, can_approve: true, can_reject: true, can_rollback: false }), ...s.edits] };
      return s;
    },
    actOldPost: async ({ id }, kind) => change(id, kind === "approve" ? { status: "verified", can_rollback: true } : kind === "reject" ? { status: "rejected" } : kind === "check" ? { status: "verified", can_rollback: true } : { status: "rolled_back" }),
  };
}
