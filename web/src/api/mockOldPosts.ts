import { ApiRequestError, type OldPostsApi, type OldText, type OldTextBlock, type OldTextPair, type SiteEditItem, type SiteEditState } from "./types";

/** Старые записи WordPress в демо (Issue #1590). Сервер и сайт не вызываются. */
const SITE = "https://example.ru";
const at = "2026-12-24T09:00:00+00:00";

export const demoOldEdit = (over: Partial<SiteEditItem> = {}): SiteEditItem => ({
  id: "o1", publication_id: "", old: true, auto: false, post_url: `${SITE}/kak-vybrat-kuhnyu/`, field: "title", link: null, retire: null, before: "Кухни", after: "Как выбрать кухню: таблица размеров", basis: "manual",
  status: "verified", status_text: "", error: null, before_sha: "a".repeat(64), created_at: at, expires_at: "2026-12-27T09:00:00+00:00", verified_at: at,
  can_approve: false, can_reject: false, can_rollback: true, can_check: false, ...over,
});

export const demoOldPosts = (over: Partial<SiteEditState> = {}): SiteEditState => ({
  available: true, reason: null, enabled: false, site_url: SITE, note: "", limits: { per_day: 5, used_today: 1, title_max: 200, excerpt_max: 500 },
  posts: [], edits: [demoOldEdit()], journal: [], old: { open: true, enabled: true, allowed: true, auto: true, text: true, retire: null, current: true }, ...over,
});

const block = (kind: OldTextBlock["kind"], text: string, n = 0): OldTextBlock => ({ kind, text, n });
const VIDEO = "видео (www.youtube.com)";
const FORM = "форма";
const PHOTO = "картинка (example.ru)";
export const demoOldText: OldText = {
  url: `${SITE}/kak-vybrat-kuhnyu/`, title: "Кухни", words: 27, draft: "Наша компания предлагает кухни на любой вкус. Мы работаем давно и делаем хорошо.\n\n{{вставка 1}}\n\nСмотрите видео о том, как собирают кухню.\n\n{{вставка 2}}\n\nЗвоните, мы ответим на вопросы.\n\n{{вставка 3}}", min: 500, max: 100000,
  blocks: [
    block("p", "Наша компания предлагает кухни на любой вкус. Мы работаем давно и делаем хорошо."),
    block("insert", PHOTO, 1), block("p", "Смотрите видео о том, как собирают кухню."), block("insert", VIDEO, 2),
    block("p", "Звоните, мы ответим на вопросы."), block("insert", FORM, 3),
  ],
  inserts: [{ n: 1, what: PHOTO, must: false }, { n: 2, what: VIDEO, must: true }, { n: 3, what: FORM, must: true }],
};
export const demoOldTexts: OldTextPair = {
  before: demoOldText.blocks,
  after: [
    block("p", "Кухню удобно выбирать в три шага: снять размеры, решить, где плита и мойка, и только потом смотреть фасады."),
    block("h", "Какие размеры снять"),
    block("p", "Измерьте длину стен, высоту потолка и расстояние до окна. Отметьте на листе трубы и розетки."),
    block("li", "ширина прохода между рядами;"), block("li", "высота столешницы под ваш рост."),
    block("h", "Как проходит сборка"), block("p", "На видео мастера собирают угловую кухню."), block("insert", VIDEO, 1),
    block("insert", FORM, 2),
  ],
  dropped: [PHOTO], moved: [FORM],
};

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
      if (field === "text") {
        if (value.trim().length < demoOldText.min) throw new ApiRequestError("draft_short", 422);
        s = { ...s, edits: [demoOldEdit({ id: `o${s.edits.length + 1}`, post_url: url.trim(), field, before: "Прежний текст, слов: 27", after: "Новый текст, слов: 58", status: "proposed", verified_at: null, can_approve: true, can_reject: true, can_rollback: false }), ...s.edits] };
        return s;
      }
      if (field === "merge" || field === "trash") {
        const goal = field === "merge" ? value.trim() : "";
        if (goal && !goal.includes("example.ru")) throw new ApiRequestError("target_foreign", 409);
        const retire = { url: goal, title: goal ? "Как выбрать кухню: размеры и сроки" : "", words: 210, headings: ["С чего начать", "Сколько стоит"], linked: 2, visits: 3 };
        s = { ...s, edits: [demoOldEdit({ id: `o${s.edits.length + 1}`, post_url: url.trim(), field, retire, before: "Статья «Кухни на заказ», слов: 210", after: goal ? `Адрес ведет на «${retire.title}»` : "Статья в корзине WordPress, ее адрес отвечает ошибкой", status: "proposed", verified_at: null, can_approve: true, can_reject: true, can_rollback: false }), ...s.edits] };
        return s;
      }
      if (/[<>]/.test(value)) throw new ApiRequestError("bad_value", 422);
      s = { ...s, edits: [demoOldEdit({ id: `o${s.edits.length + 1}`, post_url: url.trim(), field, before: field === "title" ? "Фасады" : "", after: value.trim(), status: "proposed", verified_at: null, can_approve: true, can_reject: true, can_rollback: false }), ...s.edits] };
      return s;
    },
    readOldPost: async (url) => {
      if (!url.includes("example.ru")) throw new ApiRequestError("foreign_site", 409);
      return { ...demoOldText, url };
    },
    oldPostText: async () => demoOldTexts,
    actOldPost: async ({ id }, kind) => change(id, kind === "approve" ? { status: "verified", can_rollback: true } : kind === "reject" ? { status: "rejected" } : kind === "check" ? { status: "verified", can_rollback: true } : { status: "rolled_back" }),
  };
}
