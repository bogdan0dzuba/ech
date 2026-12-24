import { describe, expect, it } from "vitest";
import type { RepoAccess } from "./api/types";
import { accessExpiryNote, APP_AUTO_MERGE_LABEL, APP_AUTO_MERGE_RISKS, APP_AUTO_MERGE_VERSION, APP_CONSENT_LABEL, APP_CONSENT_RISKS, APP_CONSENT_VERSION, APP_DISCONNECT_NOTE, APP_REMOTE_NOTE, articleSiteNote, CONSENT_RISKS, DISCONNECT_NOTE, expiryNote, isApp, repoStateNote, safePrUrl } from "./repoAccess";
import { repoErrorText, repoReasonText } from "./errors";
import { ApiRequestError } from "./api/types";

const NOW = Date.parse("2026-12-16T12:00:00Z");
const base: RepoAccess = { status: "none", reason: null, repo: null, token_mask: null, expires_at: null, checked_at: null, format: null, format_source: null, proposal: null, consent_version: "v", consent_current: true, auto_merge: false, auto_merge_outdated: false, auto_merge_version: "am", method: null, app_available: false, app_consent_version: "", app_page: null };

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
    ["none", null, "not_connected", /Блог не подключен/],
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
    expect(articleSiteNote({ kind: "awaiting_page", mismatch: true, stuck: false })).toMatch(/не такие, как в готовой/);
    expect(articleSiteNote({ kind: "awaiting_page", mismatch: false, stuck: true })).toMatch(/за 6 часов не подтвердилась/);
  });
});

describe("статья в блоге на поддомене (Issue #620)", () => {
  it("страницы еще нет: проверяем сами, без слов про Тильду, слияние и «вышла»", () => {
    const wait = articleSiteNote({ kind: "awaiting_page", place: "blog", mismatch: false, stuck: false })!;
    expect(wait).toMatch(/ждем, когда ее страница откроется/);
    const stuck = articleSiteNote({ kind: "awaiting_page", place: "blog", mismatch: false, stuck: true })!;
    expect(stuck).toMatch(/команда Echo AI уже знает/);
    for (const t of [wait, stuck]) expect(t).not.toMatch(/Тильд|слиян|репозитор|вышла/i);
    expect(articleSiteNote({ kind: "awaiting_page", place: "blog", mismatch: true, stuck: false })).toMatch(/не такие, как в готовой/);
  });
});

describe("статья в канале репозитория", () => {
  it("открытый и слитый запрос, правки владельца", () => {
    expect(articleSiteNote({ kind: "awaiting", merged: false })).toBe("Ждет слияния в вашем репозитории");
    expect(articleSiteNote({ kind: "awaiting", merged: false, held: true })).toMatch(/Сливать запрос не нужно, выпустим сами/); // решение 1344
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
    expect(CONSENT_LABEL).toMatch(/сливать эти запросы в основную ветку: со статьями не раньше чем через час .*, с правками страниц сразу/);
    expect(CONSENT_RISKS.join("\n")).toMatch(/вашим токеном[^]*нажмите «Выключить»[^]*ваш выбор сохраняется/);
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

describe("кто сливает запросы", () => {
  it("в списках подключений: сливаем мы при включенном автослиянии, иначе вы", () => {
    for (const method of ["token", "app"] as const) {
      expect(repoStateNote({ ...base, status: "active", method, auto_merge: true }).note).toMatch(/сливаем их мы/);
      expect(repoStateNote({ ...base, status: "active", method, auto_merge: false }).note).toMatch(/сливаете их вы/);
    }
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

const app: RepoAccess = { ...base, status: "active", method: "app", repo: "o/r", app_available: true, app_consent_version: APP_CONSENT_VERSION, app_page: "https://github.com/apps/echo-ai-clients", consent_version: APP_CONSENT_VERSION };

describe("доступ через приложение GitHub", () => {
  it("isApp: только строка с доступом и методом app", () => {
    expect(isApp(app)).toBe(true);
    expect(isApp({ ...app, status: "none", method: null })).toBe(false);
    expect(isApp({ ...app, method: "token" })).toBe(false);
    expect(isApp({ ...app, method: null })).toBe(false);
  });
  it("срока токена у приложения нет, фраза «GitHub не сообщил срок токена» не показывается", () => {
    expect(accessExpiryNote(app, NOW)).toBeNull();
    expect(accessExpiryNote({ ...app, method: "token" }, NOW)?.text).toMatch(/не сообщил срок токена/);
  });
  it("состояние для списков: через приложение, причины needs_action говорят, что делать на GitHub", () => {
    expect(repoStateNote(app).note).toMatch(/через приложение GitHub/);
    expect(repoStateNote({ ...app, status: "no_format" }).state).toBe("in_progress");
    const gone = repoStateNote({ ...app, status: "needs_action", reason: "app_removed" });
    expect(gone.state).toBe("action_required");
    expect(gone.note).toMatch(/удалено из GitHub/);
    expect(repoStateNote({ ...app, status: "needs_action", reason: "app_repo_removed" }).note).toMatch(/Репозиторий убран/);
    // решение 895 (1): репозиторий продукта называется прямо и у ключа клиента, и у приложения
    expect(repoStateNote({ ...app, status: "needs_action", reason: "repo_protected" }).note).toMatch(/программного продукта/);
    expect(repoStateNote({ ...app, method: "token", status: "needs_action", reason: "repo_not_allowed" }).note).toMatch(/репозиторий статей/);
    expect(repoStateNote({ ...app, status: "needs_action", reason: "app_suspended" }).note).toMatch(/приостановлена/);
    expect(repoStateNote({ ...app, status: "needs_action", reason: "x" }).note).not.toMatch(/токен/);
    expect(repoStateNote({ ...app, status: "needs_action", reason: null }).note).not.toMatch(/токен/);
  });
  it("тексты согласия честно называют права, от чьего имени работаем, сборку и отзыв", () => {
    expect(APP_CONSENT_VERSION).toBe("2026-12-25.2");
    expect(APP_AUTO_MERGE_VERSION).toBe("2026-12-24.2");
    const risks = APP_CONSENT_RISKS.join("\n");
    for (const part of [/Echo-AI-clients/, /Contents/, /Pull requests/, /\.github\/workflows/, /echo-ai-clients\[bot\]/, /сборку/, /48 часов/, /7 суток/, /Configure/, /echo\//]) expect(risks).toMatch(part);
    expect(risks).not.toMatch(/ваш токен/);
    expect(APP_CONSENT_LABEL).toMatch(/сливать эти запросы в основную ветку: со статьями не раньше чем через час .*, с правками страниц сразу/);
    expect(risks).toMatch(/от имени приложения[^]*нажмите «Выключить»[^]*ваш выбор сохраняется/);
    expect(APP_AUTO_MERGE_RISKS.join("\n")).toMatch(/приложение Echo AI \(echo-ai-clients\[bot\]\)/);
    expect(APP_AUTO_MERGE_RISKS.join("\n")).not.toMatch(/вашим токеном|ваш токен/);
    expect(APP_AUTO_MERGE_LABEL).toMatch(/приложению Echo AI/);
  });
  it("отключение: токена нет, отзывать нечего, приложение убирается на GitHub; без «ё» и обещаний", () => {
    expect(APP_DISCONNECT_NOTE).toMatch(/отзывать нечего/);
    expect(APP_DISCONNECT_NOTE).toMatch(/Configure/);
    expect(APP_DISCONNECT_NOTE).toMatch(/останутся в вашем репозитории/);
    expect(APP_REMOTE_NOTE).toMatch(/Configure/);
    const text = JSON.stringify([APP_CONSENT_RISKS, APP_CONSENT_LABEL, APP_AUTO_MERGE_RISKS, APP_AUTO_MERGE_LABEL, APP_DISCONNECT_NOTE, APP_REMOTE_NOTE]);
    expect(text).not.toMatch(/[ёЁ]/);
    expect(text).not.toMatch(/гарантир/i);
  });
  it("коды возврата GitHub и причины приложения: русский текст без имен кодов, у приложения свои тексты вместо «токена»", async () => {
    const { githubAppErrorText, githubConnectErrorText } = await import("./errors");
    for (const code of ["denied", "session_expired", "oauth_failed", "consent_outdated", "install_requested", "no_repo", "network", "service_hold", "place_blog", "no_site", "repo_not_found", "contents_unreadable", "pulls_unreadable", "archived", "repo_moved", "busy", "rate_limited", "app_removed", "app_repo_removed", "app_suspended", "repo_protected", "repo_not_allowed"]) {
      const t = githubConnectErrorText(code);
      expect(t, code).toBeTruthy();
      expect(t, code).not.toMatch(/[ёЁ]/);
      expect(t, code).not.toMatch(/\b[a-z]+(_[a-z]+)+\b/);
      expect(t, code).not.toMatch(/Не удалось подключить GitHub/);
    }
    expect(githubConnectErrorText("install_requested")).toMatch(/владельцу/);
    expect(githubConnectErrorText("no_repo")).toMatch(/добавьте репозиторий/);
    expect(githubConnectErrorText("new_code")).toBe("Не удалось подключить GitHub (код: new_code).");
    expect(githubConnectErrorText(null)).toBeNull();
    expect(repoReasonText("repo_not_found", "app")).not.toMatch(/токен/i);
    expect(repoReasonText("repo_not_found", "token")).toMatch(/токену/);
    expect(repoReasonText("repo_not_found")).toMatch(/токену/);
    expect(repoReasonText("app_removed")).toMatch(/удалено/);
    expect(githubAppErrorText(new ApiRequestError("not_configured", 503))).toMatch(/токеном/);
    expect(githubAppErrorText(new ApiRequestError("no_choice", 404))).toMatch(/10 минут/);
    expect(githubAppErrorText(new ApiRequestError("service_hold", 409))).toBe(repoErrorText(new ApiRequestError("service_hold", 409)));
  });
});

describe("repoStateNote: предложение формата", () => {
  const prop = { proposed_at: "2026-12-18T10:00:00Z", hash: "h", source: "detect" as const, confidence: "high" as const, reasons: [], product_code: false, dir: "d", file: "{slug}.md", url: "https://a.ru/{slug}/", body: "markdown" as const, sample_url: null, needs_article: false, stale: false };
  it("высокая уверенность и свежее: нужно подтверждение", () => {
    expect(repoStateNote({ ...base, status: "no_format", proposal: prop })).toEqual({ state: "action_required", note: "Нужно ваше подтверждение формата статьи: пока статьи не выходят" });
  });
  it("не хватает статьи: действие, даже если предложение устарело", () => {
    for (const stale of [false, true])
      expect(repoStateNote({ ...base, status: "no_format", proposal: { ...prop, confidence: "team", needs_article: true, stale } })).toMatchObject({ state: "action_required", note: expect.stringContaining("одна статья") });
  });
  it("team, устаревшее или нет предложения: как раньше", () => {
    for (const proposal of [{ ...prop, confidence: "team" as const }, { ...prop, stale: true }, null]) {
      expect(repoStateNote({ ...base, status: "no_format", proposal }).state).toBe("in_progress");
    }
  });
});
