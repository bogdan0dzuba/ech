import { describe, expect, it } from "vitest";
import type { RepoAccess } from "./api/types";
import { articleSiteNote, CONSENT_RISKS, DISCONNECT_NOTE, expiryNote, repoStateNote, safePrUrl } from "./repoAccess";
import { repoErrorText, repoReasonText } from "./errors";
import { ApiRequestError } from "./api/types";

const NOW = Date.parse("2026-12-16T12:00:00Z");
const base: RepoAccess = { status: "none", reason: null, repo: null, token_mask: null, expires_at: null, checked_at: null, format: null, consent_version: "v", consent_current: true, auto_merge: false, auto_merge_outdated: false, auto_merge_version: "am" };

describe("срок токена", () => {
  it("нет срока: «нет данных», а не «бессрочный»", () => {
    expect(expiryNote(null, NOW)).toEqual({ tone: "info", text: "GitHub не сообщил срок токена: следите за ним сами" });
  });
  it("закончился: красным", () => {
    expect(expiryNote("2026-12-01T00:00:00Z", NOW)?.tone).toBe("crit");
    expect(expiryNote("2026-12-16T12:00:00Z", NOW)?.tone).toBe("crit");
  });
  it("за 14 дней и меньше: предупреждение с числом дней", () => {
    const n = expiryNote("2026-12-30T11:00:00Z", NOW);
    expect(n?.tone).toBe("warn");
    expect(n?.text).toContain("осталось 14 дн.");
    expect(expiryNote("2026-12-31T13:00:00Z", NOW)?.tone).toBe("info");
  });
  it("нечитаемая дата не выдается за срок", () => {
    expect(expiryNote("вчера", NOW)).toBeNull();
  });
});

describe("состояние для списков", () => {
  it.each([
    ["none", null, "not_connected", /не выдан/],
    ["none", "site_changed", "not_connected", /Адрес сайта изменился/],
    ["no_format", null, "in_progress", /ждем настройки формата/],
    ["active", null, "connected", /сливаете их вы/],
    ["needs_action", "token_invalid", "action_required", /перестал работать/],
  ] as const)("%s/%s", (status, reason, state, note) => {
    const r = repoStateNote({ ...base, status, reason });
    expect(r.state).toBe(state);
    expect(r.note).toMatch(note);
  });
});

describe("статья в канале Тильды", () => {
  it("запись есть, страницы нет: проверяем сами, без слов про слияние и обещаний «вышла»", () => {
    const wait = articleSiteNote({ kind: "awaiting_page", mismatch: false, stuck: false })!;
    expect(wait).toMatch(/ждем, когда ее страница откроется/);
    expect(wait).not.toMatch(/слиян|репозитор/);
    expect(articleSiteNote({ kind: "awaiting_page", mismatch: true, stuck: false })).toMatch(/не такие, как в согласованной/);
    expect(articleSiteNote({ kind: "awaiting_page", mismatch: false, stuck: true })).toMatch(/за 6 часов не подтвердилась/);
  });
});

describe("статья в канале репозитория", () => {
  it("открытый и слитый запрос, правки владельца", () => {
    expect(articleSiteNote({ kind: "awaiting", merged: false })).toBe("Ждет слияния в вашем репозитории");
    expect(articleSiteNote({ kind: "awaiting", merged: true })).toBe("Слито, ждем выкладку сайта");
    expect(articleSiteNote({ kind: "published_note", note: "owner_edited" })).toMatch(/правками владельца сайта/);
    expect(articleSiteNote({ kind: "published_note", note: "version_unchecked" })).toMatch(/сверить не с чем/);
    expect(articleSiteNote(null)).toBeNull();
    expect(articleSiteNote(undefined)).toBeNull();
    expect(articleSiteNote({ kind: "новое" })).toBeNull();
  });
  it("ссылка на запрос только github.com и номер", () => {
    expect(safePrUrl("https://github.com/acme/site/pull/7")).toBe("https://github.com/acme/site/pull/7");
    for (const bad of ["javascript:alert(1)", "http://github.com/a/b/pull/1", "https://evil.example/a/b/pull/1", "https://github.com/a/b/pull/1?x=1", "https://github.com/a/b/issues/1", "https://github.com.evil.example/a/b/pull/1", null, undefined, ""]) {
      expect(safePrUrl(bad as string | null | undefined), String(bad)).toBeNull();
    }
  });
});

describe("тексты", () => {
  it("риски названы честно: от чьего имени, ветки, одобрение, утечка, схема", () => {
    const text = CONSENT_RISKS.join(" ");
    for (const part of [/от вашего имени/, /echo\//, /одобрение не автора/, /утечке/, /pull request/, /схеме вашего сайта/]) expect(text).toMatch(part);
    expect(DISCONNECT_NOTE).toMatch(/останутся в вашем репозитории/);
    expect(DISCONNECT_NOTE).toMatch(/только по адресу страницы/);
  });
  it("все тексты без буквы «ё» и без обещаний", () => {
    const text = JSON.stringify([CONSENT_RISKS, DISCONNECT_NOTE]);
    expect(text).not.toMatch(/[ёЁ]/);
    expect(text).not.toMatch(/гарантир/i);
  });
  it("коды причин и ошибок: русский текст, незнакомый код без догадок, ответ GitHub не копируется", () => {
    for (const code of ["consent_required", "consent_outdated", "not_fine_grained", "repo", "token_invalid", "repo_not_found", "archived", "contents_unreadable", "pulls_unreadable", "forbidden", "repo_moved", "network", "unexpected", "rate_limited", "busy", "reconnect_needed", "site_changed"]) {
      const t = repoReasonText(code);
      expect(t, code).toBeTruthy();
      expect(t, code).not.toMatch(/[ёЁ]/);
      expect(t, code).not.toMatch(/\b[a-z]+(_[a-z]+)+\b/); // не показываем внутренние имена кодов (snake_case)
      expect(repoErrorText(new ApiRequestError(code, 422)), code).toBe(t);
    }
    expect(repoReasonText(null)).toBeNull();
    expect(repoReasonText("x".repeat(100))).toBe(`Причина: ${"x".repeat(40)}.`);
  });
});

describe("текст согласия называет то, что мы делаем с токеном (приемка 736)", () => {
  it("чтение файлов, ветки echo/…, запросы на слияние, не пишем в основную ветку", async () => {
    const { CONSENT_LABEL, CONSENT_RISKS } = await import("./repoAccess");
    expect(CONSENT_LABEL).toMatch(/читать файлы/);
    expect(CONSENT_LABEL).toMatch(/ветки echo/);
    expect(CONSENT_LABEL).toMatch(/В основную ветку Echo AI не пишет/);
    const risks = CONSENT_RISKS.join("\n");
    expect(risks).toMatch(/сам открыть и слить/);
    expect(risks).toMatch(/одобрением другим человеком/);
    expect(risks).not.toMatch(/мы сообщим/i);
  });
  it("отзыв в GitHub: «принял запрос», письмо владельцу токена", async () => {
    const { REMOTE_OK, DISCONNECT_NOTE } = await import("./repoAccess");
    expect(REMOTE_OK).toMatch(/принял запрос на отзыв/);
    expect(DISCONNECT_NOTE).toMatch(/необратим/);
    expect(DISCONNECT_NOTE).toMatch(/письмо/);
  });
});

describe("состояние запроса на слияние: неизвестное не выдается за «открыт» (приемка 736, Б2)", () => {
  it("false: ждет слияния; true: слито; null: неизвестно, проверьте в репозитории", async () => {
    const { articleSiteNote } = await import("./repoAccess");
    expect(articleSiteNote({ kind: "awaiting", merged: false })).toMatch(/Ждет слияния/);
    expect(articleSiteNote({ kind: "awaiting", merged: true })).toMatch(/Слито/);
    const unknown = articleSiteNote({ kind: "awaiting", merged: null })!;
    expect(unknown).toMatch(/неизвестно/);
    expect(unknown).not.toMatch(/Ждет слияния/);
  });
});
