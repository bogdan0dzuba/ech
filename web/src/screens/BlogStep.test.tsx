import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError } from "../api/types";
import type { Api, BlogPlace, Engine, Me, PublishConnection, SiteProbe } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { wordpressReturnText } from "../errors";
import { BlogConnect, BlogStatusLine } from "./BlogConnect";
import Connect from "./Connect";

// Шаг «Блог» мастера: экран «Подключение блога» (поручение владельца 18.12.2026, docs/CONNECT-BLOG.md). Адрес, статус с сервера,
// четыре действия и «Проверить подключение»; остальное свернуто. Сохраненный адрес блога успехом не считается.

// По умолчанию клиент уже ответил «на поддомене» (решение 768): тесты блога ниже проверяют путь поддомена. Без ответа: place null.
const meWith = (engine: Engine, place: BlogPlace | null = "subdomain", blogUrl: string | null = null): Me => ({
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
  site: { url: "https://ventprom.example", engine, metrika_counter_id: null, webmaster_host_id: null, blog_place: place, blog_url: blogUrl },
});
const pc = (over: Partial<PublishConnection> = {}): PublishConnection => ({
  state: "action_required",
  kind: "blog",
  reason: "place_unknown",
  fix: "place_unknown",
  handoff: null,
  handoff_at: null,
  blog_place: null,
  blog_url: null,
  ...over,
});
/** Проба сайта как у Лиды: Astro, раздел /blog/ найден по ссылке. */
const astroProbe: SiteProbe = {
  url: "https://ventprom.example",
  checked_at: "2026-12-18T06:00:00Z",
  status: "ok",
  reason: null,
  engine: "static",
  generator: "astro",
  counters: { status: "found", ids: ["1"] },
  blog: { status: "found", url: "https://ventprom.example/blog/", via: "link" },
};
const blogView = (over: Record<string, unknown> = {}) => ({
  configured: false,
  enabled: false,
  state: "not_configured",
  host: null,
  suggested_host: "blog.ventprom.example",
  site_url: "https://ventprom.example",
  description: "",
  metrika_id: null,
  indexable: true,
  issues: [],
  records: null,
  primary_records: "cname",
  ownership: { verified: false, verified_at: null, method: null },
  dns: { status: null, checked_at: null, problems: [] },
  ...over,
});

function Where() {
  const loc = useLocation();
  return <span data-testid="where">{loc.pathname + loc.search}</span>;
}
function Ready() {
  const { state } = useSession();
  if (state.status !== "ready") return null;
  return (
    <>
      <Where />
      <Connect />
    </>
  );
}
function Line() {
  return useSession().state.status === "ready" ? <BlogStatusLine /> : null;
}
async function show(me: Me, path: string, over: Record<string, unknown> = {}) {
  const api = {
    siteReport: vi.fn().mockResolvedValue({ week_start: null, week_end: null, lines: [], waiting: "no_sources", bot: true, chats: [] }),
    me: vi.fn(async () => me),
    getProbe: vi.fn().mockResolvedValue(null),
    getPublishConnection: vi.fn().mockResolvedValue(pc()),
    setPublishHandoff: vi.fn(async (mode: string | null) => pc({ state: mode === "agent" || mode === "developer" ? "developer_pending" : "action_required", handoff: mode as PublishConnection["handoff"], handoff_at: "2026-12-18T06:00:00Z" })),
    checkPublishConnection: vi.fn().mockResolvedValue({ ...pc({ state: "connected", kind: "repo", reason: null, fix: null }), check: { ran: true, kind: "repo", error: null, problem: null } }),
    getSiteEdit: vi.fn().mockResolvedValue({ old: { open: false } }),
    getDzenAccess: vi.fn().mockResolvedValue({ url: null, telegram: null }),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
    getRepoAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, consent_version: "v" }),
    getBlog: vi.fn().mockResolvedValue(blogView()),
    saveBlogPlace: vi.fn(),
    saveBlog: vi.fn().mockResolvedValue(blogView()),
    saveSite: vi.fn(),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}


/** Текст карточки без свернутого раздела «Другие способы и настройки»: то, что клиент видит сразу. */
function visibleText(): string {
  const card = document.querySelector("[data-blog-connect]")!.cloneNode(true) as HTMLElement;
  card.querySelectorAll("details").forEach((d) => d.remove());
  return card.textContent ?? "";
}

describe("шаг «Блог»: экран «Подключение блога»", () => {
  beforeEach(() => window.localStorage.clear());

  describe("блог на поддомене работал, потом сайт стал WordPress (№1206, замечания 54 и 55)", () => {
    const wp = meWith("wordpress", "subdomain");
    const readyBlog = blogView({ configured: true, enabled: true, state: "ready", host: "blog.ventprom.example", ownership: { verified: true, verified_at: null, method: "txt" } });
    const blogNow = pc({ state: "connected", reason: null, fix: null, blog_place: "subdomain", publisher: "on", checkable: true, blog_host: "blog.ventprom.example" });

    it("доступа еще нет: шаги WordPress видны сразу, сказано, где статьи сейчас", async () => {
      await show(wp, "/connect?step=access", { getPublishConnection: vi.fn().mockResolvedValue(blogNow), getBlog: vi.fn().mockResolvedValue(readyBlog) });
      await screen.findByText(/Сейчас статьи выходят в блоге blog\.ventprom\.example/);
      await screen.findByRole("heading", { name: /WordPress/ });
      expect(visibleText()).toMatch(/WordPress/);
      expect(visibleText()).toContain("WordPress не подключен");
      expect(visibleText()).not.toContain("Автопубликация доступна");
      expect(screen.getAllByRole("heading", { name: /WordPress/ })).toHaveLength(1);
      expect(document.querySelector("[data-blog-more]")!.textContent).toContain("Статьи выходят: в блоге на поддомене");
    });

    it("доступ выдан: место одно, сайт; прежний блог назван прежним", async () => {
      await show(wp, "/connect?step=access", {
        getPublishConnection: vi.fn().mockResolvedValue({ ...blogNow, kind: "wordpress" }),
        getWordPressAccess: vi.fn().mockResolvedValue({ status: "connected" }), getBlog: vi.fn().mockResolvedValue({ ...readyBlog, records: { cname: { type: "CNAME", name: "blog", value: "x" }, a: { type: "A", name: "blog", value: "1.1.1.1" }, txt: { type: "TXT", name: "t", value: "y" } } }),
      });
      await screen.findByText(/Место для новых статей теперь сам сайт/);
      const all = document.querySelector("[data-blog-connect]")!.textContent!;
      expect(all).toContain("Статьи выходят: на вашем сайте, через WordPress");
      expect(all).not.toContain("в блоге на поддомене вашего домена");
      expect(all).not.toContain("открывается с выхода первой статьи");
    });

    it("доступ WordPress перестал работать: чинить его, а не подключать блог, и не писать, что статьи выходят", async () => {
      const lost = { ...blogNow, kind: "wordpress" as const, state: "error" as const, reason: "needs_attention", fix: "wp_needs_attention" };
      await show(wp, "/connect?step=access", { getPublishConnection: vi.fn().mockResolvedValue(lost), getWordPressAccess: vi.fn().mockResolvedValue({ status: "action_required" }), getBlog: vi.fn().mockResolvedValue(readyBlog) });
      expect(await screen.findByRole("button", { name: "Разрешить доступ на сайте" })).toBeTruthy();
      const all = document.querySelector("[data-blog-connect]")!.textContent!;
      expect(all).toContain("Место для статей: на вашем сайте, через WordPress");
      expect(all).not.toContain("Статьи выходят:");
      expect(all).not.toContain("Подключить блог на поддомене");
    });

    it.each(["subdomain", null] as const)("возврат с сайта с отказом (ответ о блоге %s), статус пришел позже: причина на экране, блок WordPress один", async (place) => {
      const late = vi.fn(() => new Promise<PublishConnection>((ok) => setTimeout(() => ok(blogNow), 60)));
      await show(meWith("wordpress", place), "/connect?step=access&wordpress=no_authorize", { getPublishConnection: late, getBlog: vi.fn().mockResolvedValue(readyBlog) });
      await screen.findByText(/Сейчас статьи выходят в блоге/);
      expect(await screen.findByText(wordpressReturnText("no_authorize").text)).toBeTruthy();
      expect(document.querySelectorAll("#wp-h")).toHaveLength(1);
    });

    it.each([[false, /Отзовите пароль приложения в профиле/], [true, /удален на сайте и у нас/]] as const)("отключили WordPress (пароль на сайте удален: %s): блок переехал, итог остался", async (remote, text) => {
      let on = true;
      await show(wp, "/connect?step=access", {
        getPublishConnection: vi.fn(async () => (on ? { ...blogNow, kind: "wordpress" } : blogNow)), getBlog: vi.fn().mockResolvedValue(readyBlog),
        getWordPressAccess: vi.fn(async () => (on ? { status: "connected", version: "1" } : { status: "revoked", reason: "client" })),
        disconnectWordPress: vi.fn(async () => { on = false; return { remote_revoked: remote }; }),
      });
      await userEvent.click(await screen.findByRole("button", { name: "Отключить", hidden: true }));
      await userEvent.click(screen.getByRole("button", { name: /^Да, /, hidden: true }));
      await screen.findByText(/Сейчас статьи выходят в блоге/);
      expect(visibleText()).toMatch(text);
      expect(document.querySelectorAll("#wp-h")).toHaveLength(1);
    });

    it("блог подтвержден, но не откроется, а доступа WordPress нет: шаги WordPress тоже сразу, помеха названа", async () => {
      const broken = { ...blogNow, state: "error" as const, reason: "blog_dns", fix: "blog_dns" };
      await show(wp, "/connect?step=access", { getPublishConnection: vi.fn().mockResolvedValue(broken), getBlog: vi.fn().mockResolvedValue(readyBlog) });
      await screen.findByText("Разрешите доступ");
      expect(visibleText()).toContain("Разрешите доступ");
      expect(visibleText()).toContain("Блог не откроется");
    });

    it("доступа WordPress и блога нет: место статей не обещаем", async () => {
      await show(wp, "/connect?step=access", { getPublishConnection: vi.fn().mockResolvedValue(pc({ kind: "wordpress", reason: "no_access", fix: "no_access", blog_place: "subdomain", blog_host: null })) });
      await waitFor(() => expect(document.querySelector('[data-blog-connect="action_required"]')).toBeTruthy());
      expect(document.querySelector('[data-blog-place="wordpress"]')).toBeNull();
    });

    it("блог начат и не подтвержден, а доступ WordPress выдан: остается только выключить его", async () => {
      await show(wp, "/connect?step=access", {
        getPublishConnection: vi.fn().mockResolvedValue({ ...blogNow, kind: "wordpress", blog_host: null }), getWordPressAccess: vi.fn().mockResolvedValue({ status: "connected" }),
        getBlog: vi.fn().mockResolvedValue(blogView({ configured: true, enabled: true, state: "unverified", host: "blog.ventprom.example" })),
      });
      const rest = await waitFor(() => document.querySelector("[data-blog-leftover]") ?? Promise.reject(new Error("нет блока")));
      expect(rest.textContent).toContain("их место сам сайт");
      expect(rest.textContent).toContain("Выключить блог");
      expect(document.querySelectorAll("#blog-h")).toHaveLength(0);
    });
  });

  it("сайт как у Лиды (Astro, раздел /blog/ найден): адрес, «Мы нашли блог», главное действие «Подключить через GitHub», без технических слов", async () => {
    await show(meWith("unknown", null), "/connect?step=access", { getProbe: vi.fn().mockResolvedValue(astroProbe) });
    await screen.findByRole("heading", { name: "Подключение блога" });
    expect(await screen.findByText("https://ventprom.example/blog/")).toBeTruthy();
    await screen.findByText(/Мы нашли блог на вашем сайте/);
    for (const name of ["Подключить через GitHub", "Передать задачу ИИ-агенту", "Инструкция для разработчика", "Подключить позже"])
      expect(screen.getByRole("button", { name })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Подключить через GitHub" }).className).toContain("primary");
    // сохраненного доступа нет: проверять нечего, кнопки нет (поручение владельца 18.12, пункт 5)
    expect(screen.queryByRole("button", { name: "Проверить подключение" })).toBeNull();
    const text = visibleText();
    for (const word of ["токен", "pull request", "запрос на слияние", "Astro", "движок", "запис", "Ручная публикация"]) expect(text).not.toContain(word);
    // успеха нет: сохранен только найденный адрес
    expect(text).not.toContain("Подключено");
    expect(screen.getByText("Требуется ваше действие")).toBeTruthy();
  });

  it("движок сохранился, раздел нет: данные перечитаны, повтор не спорит с самим собой", async () => {
    const before = meWith("unknown", null);
    const meFn = vi.fn().mockResolvedValue(before);
    const saveSite = vi.fn().mockImplementation(async () => void meFn.mockResolvedValue(meWith("static", null)));
    const saveBlogPlace = vi.fn().mockRejectedValue(new ApiRequestError("unavailable", 503));
    await show(before, "/connect?step=access", { me: meFn, saveSite, saveBlogPlace, getProbe: vi.fn().mockResolvedValue(astroProbe) });
    await userEvent.click(await screen.findByRole("button", { name: "Подключить через GitHub" }));
    await waitFor(() => expect(meFn).toHaveBeenCalledTimes(2));
    await userEvent.click(await screen.findByRole("button", { name: "Подключить через GitHub" }));
    await waitFor(() => expect(saveBlogPlace).toHaveBeenCalledTimes(2));
    expect(saveSite).toHaveBeenCalledTimes(1);
  });

  it("«Подключить через GitHub» у сайта как у Лиды сам сохраняет движок и раздел, затем открывает установку приложения", async () => {
    const api = await show(meWith("unknown", null), "/connect?step=access", { getProbe: vi.fn().mockResolvedValue(astroProbe) });
    await userEvent.click(await screen.findByRole("button", { name: "Подключить через GitHub" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ url: "https://ventprom.example", engine: "static" })));
    expect(api.saveBlogPlace).toHaveBeenCalledWith("path", "https://ventprom.example/blog/");
    expect(await screen.findByRole("heading", { name: "Доступ к репозиторию сайта" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Выбрать другой способ" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Передать задачу ИИ-агенту" })).toBeNull();
  });

  it("«Передать задачу ИИ-агенту»: копирует задание на одно подключение сайта и отмечает передачу", async () => {
    const write = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText: write }, configurable: true });
    const api = await show(meWith("unknown", null), "/connect?step=access", { getProbe: vi.fn().mockResolvedValue(astroProbe) });
    await userEvent.click(await screen.findByRole("button", { name: "Передать задачу ИИ-агенту" }));
    await waitFor(() => expect(api.setPublishHandoff).toHaveBeenCalledWith("agent"));
    const copied = String(write.mock.calls[0][0]);
    expect(copied).toContain("один раз подключить сайт https://ventprom.example");
    expect(copied).toContain("https://ventprom.example/blog/");
    expect(copied).not.toMatch(/каждую утвержденную статью/);
    expect(await screen.findByText("Ожидается настройка")).toBeTruthy();
    expect(screen.getByText("Задание скопировано")).toBeTruthy();
    expect(screen.getByText(/Вы передали задачу ИИ-агенту/)).toBeTruthy();
  });

  it("копирование не удалось: передачу не отмечаем, текст открыт, «Текст отправлен» отмечает", async () => {
    Object.defineProperty(navigator, "clipboard", { value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) }, configurable: true });
    const api = await show(meWith("unknown", null), "/connect?step=access", { getProbe: vi.fn().mockResolvedValue(astroProbe) });
    await userEvent.click(await screen.findByRole("button", { name: "Передать задачу ИИ-агенту" }));
    expect(await screen.findByText("Скопируйте задание вручную")).toBeTruthy();
    expect(api.setPublishHandoff).not.toHaveBeenCalled();
    expect(document.querySelector("[data-handoff-panel=agent] details")?.hasAttribute("open")).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Текст отправлен" }));
    await waitFor(() => expect(api.setPublishHandoff).toHaveBeenCalledWith("agent"));
    expect(await screen.findByText("Задание скопировано")).toBeTruthy();
  });

  it("«Инструкция для разработчика»: копирует ТЗ, отмечает передачу, есть «Скопировать ссылку»", async () => {
    const write = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText: write }, configurable: true });
    const api = await show(meWith("unknown", null), "/connect?step=access", { getProbe: vi.fn().mockResolvedValue(astroProbe) });
    await userEvent.click(await screen.findByRole("button", { name: "Инструкция для разработчика" }));
    await waitFor(() => expect(api.setPublishHandoff).toHaveBeenCalledWith("developer"));
    expect(String(write.mock.calls[0][0])).toMatch(/^Техническое задание/);
    expect(await screen.findByText("Ожидается настройка")).toBeTruthy();
    expect(screen.getByText(/Вы передали задачу разработчику/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Скопировать ссылку" }));
    expect(String(write.mock.calls[1][0])).toContain("/handoff#");
  });

  it("«Инструкция для разработчика»: ссылку, которую страница задания не откроет, не предлагаем", async () => {
    const write = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText: write }, configurable: true });
    const blog = "https://ventprom.example/index.php?route=blog";
    await show(meWith("unknown", "path", blog), "/connect?step=access", { getProbe: vi.fn().mockResolvedValue(astroProbe) });
    await userEvent.click(await screen.findByRole("button", { name: "Инструкция для разработчика" }));
    expect(await screen.findByText(/Ссылкой эту инструкцию не отправить/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Скопировать ссылку" })).toBeNull();
    expect(String(write.mock.calls[0][0])).toContain(blog);
  });

  it("«Подключить позже» в помощнике отмечает отложенное и ведет на следующий шаг", async () => {
    const api = await show(meWith("unknown", null), "/connect?step=access&guided=1", { getProbe: vi.fn().mockResolvedValue(astroProbe) });
    await userEvent.click(await screen.findByRole("button", { name: "Подключить позже" }));
    await waitFor(() => expect(api.setPublishHandoff).toHaveBeenCalledWith("later"));
    await waitFor(() => expect(screen.getByTestId("where").textContent).toContain("step=done"));
  });

  it("проверка узнала, что сайт на WordPress: кабинет перечитывает движок (№1206)", async () => {
    const wp = { state: "connected", kind: "wordpress", reason: null, fix: null, checkable: true } as const;
    const api = await show(meWith("unknown"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "error", kind: "blog", reason: "engine_unknown", fix: "engine_unknown", checkable: true })),
      checkPublishConnection: vi.fn().mockResolvedValue({ ...pc(wp), check: { ran: true, kind: "wordpress", error: null, problem: null } }),
    });
    const before = api.me.mock.calls.length;
    await userEvent.click(await screen.findByRole("button", { name: "Проверить подключение" }));
    await waitFor(() => expect(api.me.mock.calls.length).toBe(before + 1));
  });

  it("«Проверить подключение» есть только при сохраненном доступе, спрашивает сервер и показывает свежий статус", async () => {
    const api = await show(meWith("static", "path", "https://ventprom.example/blog/"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "team_pending", kind: "repo", reason: "format_pending", fix: null, checkable: true })),
      checkPublishConnection: vi.fn().mockResolvedValue({ ...pc({ state: "connected", kind: "repo", reason: null, fix: null, publisher: "on", merge: "auto", checkable: true }), check: { ran: true, kind: "repo", error: null, problem: null } }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить подключение" }));
    await waitFor(() => expect(api.checkPublishConnection).toHaveBeenCalled());
    expect(await screen.findByText("Автопубликация доступна")).toBeTruthy();
    expect(screen.getByText("Проверили только что: доступ работает.")).toBeTruthy();
    // подключено: действия подключения больше не нужны, ручная публикация не предлагается
    expect(screen.queryByRole("button", { name: "Подключить через GitHub" })).toBeNull();
    expect(document.querySelector("[data-manual-publishing]")).toBeNull();
  });

  describe("формат статей ждет человека (№1206, замечание 48)", () => {
    const url = "https://ventprom.example/blog/{slug}/";
    const proposal = { proposed_at: "2026-12-18T10:00:00Z", hash: "h1", source: "detect", confidence: "high", reasons: [], product_code: false, dir: "blog", file: "{slug}.md", url, body: "markdown", sample_url: null, stale: false };
    const repo = { status: "no_format", reason: null, repo: "a/site", method: "token", token_mask: "…1", checked_at: null, expires_at: null, format: null, format_source: null, consent_current: true, consent_version: "v", auto_merge: false, proposal };
    const confirmed = { ...repo, status: "active", proposal: null, format: { dir: "blog", url } };
    const waits = pc({ state: "team_pending", kind: "repo", reason: "format_pending", fix: null, format_wait: "confirm", checkable: true });
    const ready = pc({ state: "connected", kind: "repo", reason: null, fix: null, publisher: "on", merge: "auto", checkable: true });
    const site = meWith("static", "path", "https://ventprom.example/blog/");
    const calls = {
      getRepoAccess: vi.fn().mockResolvedValue(repo),
      confirmRepoFormat: vi.fn().mockResolvedValue(confirmed),
      getPageEdit: vi.fn().mockResolvedValue({ available: false, reason: "no_access", enabled: false, edits: [] }),
      checkRepoAccess: vi.fn().mockResolvedValue({ ...confirmed, auto_merge: true, problem: null }),
      checkPublishConnection: vi.fn().mockResolvedValue({ ...ready, check: { ran: true, kind: "repo", error: null, problem: null } }),
    };

    // «Проверить доступ» меняет карточку и перечитывает статус, «Проверить подключение» отвечает статусом само
    it.each(["Проверить доступ", "Проверить подключение"])("подтвердили: верхний статус перечитан, а позднее прежнее чтение не перекрывает ответ «%s»", async (button) => {
      let late: (r: PublishConnection) => void = () => {};
      const get = vi.fn().mockResolvedValueOnce(waits).mockReturnValueOnce(new Promise((r) => (late = r))).mockResolvedValue(ready);
      await show(site, "/connect?step=access", { ...calls, getPublishConnection: get });
      expect(await screen.findByText("Требуется ваше действие")).toBeTruthy();
      expect(get).toHaveBeenCalledTimes(1);
      await userEvent.click(screen.getByRole("button", { name: "Подтвердить", hidden: true }));
      await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
      await userEvent.click(await screen.findByRole("button", { name: button, hidden: true }));
      expect(await screen.findByText("Автопубликация доступна")).toBeTruthy();
      await act(async () => late(waits));
      expect(screen.getByText("Автопубликация доступна")).toBeTruthy();
    });

    it("карточка открыта главной кнопкой: статус тоже перечитан", async () => {
      const get = vi.fn().mockResolvedValue(pc({ kind: "repo", reason: "no_access", fix: "no_access" }));
      await show(site, "/connect?step=access", { ...calls, getPublishConnection: get, getProbe: vi.fn().mockResolvedValue(astroProbe) });
      await userEvent.click(await screen.findByRole("button", { name: "Подключить через GitHub" }));
      const confirm = await screen.findByRole("button", { name: "Подтвердить" });
      const before = get.mock.calls.length;
      await userEvent.click(confirm);
      await waitFor(() => expect(get.mock.calls.length).toBe(before + 1));
    });

    /** Экран, у которого данные сайта можно перечитать, а ответы о статусе приходят по команде. */
    async function slow(first: PublishConnection, next: Me) {
      const late: { checked: (r: unknown) => void; read: ((r: PublishConnection) => void)[]; fail: ((e: Error) => void)[] } = { checked: () => {}, read: [], fail: [] };
      const get = vi.fn().mockResolvedValueOnce(first).mockImplementation(() => new Promise((r, f) => (late.read.push(r), late.fail.push(f))));
      const Again = () => { const s = useSession(); return <button onClick={() => void s.refreshQuiet()}>Перечитать</button>; };
      const Screen = () => (useSession().state.status === "ready" ? <BlogConnect /> : null);
      const api = { ...calls, me: vi.fn().mockResolvedValueOnce(site).mockResolvedValue(next), getPublishConnection: get, getProbe: vi.fn().mockResolvedValue(null), getBlog: vi.fn().mockResolvedValue(blogView()), getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
        checkPublishConnection: vi.fn(() => new Promise((r) => (late.checked = r))) };
      render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Again /><Screen /></MemoryRouter></SessionProvider></ApiProvider>);
      await screen.findByRole("button", { name: "Проверить подключение" });
      return { late, get };
    }
    const press = (name: string) => userEvent.click(screen.getByRole("button", { name, hidden: true }));
    const checkedAs = (r: PublishConnection) => ({ ...r, check: { ran: true, kind: "repo", error: null, problem: null } });
    const moved = meWith("static", "path", "https://ventprom.example/news/");

    it("подтвердили во время проверки: ее поздний ответ не отменяет более новое чтение", async () => {
      const { late, get } = await slow(waits, site);
      await press("Проверить подключение");
      await press("Подтвердить");
      await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
      await act(async () => late.checked(checkedAs(waits)));
      expect(screen.getByText(/свежий статус выше/)).toBeTruthy();
      await act(async () => late.read[0](ready));
      expect(screen.getByText("Автопубликация доступна")).toBeTruthy();
    });

    it.each([[{ ran: false, error: "rate_limited", problem: null }, /не чаще раза в 10 секунд/], [{ ran: true, error: null, problem: "timeout" }, /временной ошибки/]])("проверка не удалась, а статус уже новее: говорим о проверке %o", async (result, want) => {
      const { late, get } = await slow(waits, site);
      await press("Проверить подключение");
      await press("Подтвердить");
      await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
      await act(async () => late.checked({ ...waits, check: { kind: "repo", ...result } }));
      expect(screen.getByText(want)).toBeTruthy();
      expect(screen.queryByText(/Проверили только что/)).toBeNull();
    });

    it("проверка не шла, а статус уже новее: нажатие не молчит и не говорит «проверили»", async () => {
      const { late, get } = await slow(waits, site);
      await press("Проверить подключение");
      await press("Подтвердить");
      await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
      await act(async () => late.checked({ ...waits, check: { ran: false, kind: null, error: null, problem: null } }));
      expect(screen.getByText(/^Данные за это время изменились/)).toBeTruthy();
    });

    it("адрес раздела сменился во время проверки: статус нового адреса показан", async () => {
      const { late, get } = await slow(ready, moved);
      await press("Проверить подключение");
      await press("Перечитать");
      await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
      await act(async () => late.checked(checkedAs(waits)));
      expect(screen.queryByText("Требуется ваше действие")).toBeNull();
      await act(async () => late.read[0](ready));
      expect(screen.getByText("Автопубликация доступна")).toBeTruthy();
    });

    it("ошибка устаревшего чтения не ложится поверх свежего статуса", async () => {
      const { late, get } = await slow(waits, moved);
      await press("Подтвердить");
      await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
      await press("Проверить подключение");
      await act(async () => late.checked(checkedAs(ready)));
      await act(async () => late.fail[0](new Error("сбой")));
      expect(screen.getByText("Автопубликация доступна")).toBeTruthy();
      expect(screen.queryByRole("alert")).toBeNull();
    });

    it("строка на «Статьях» при ходе клиента есть, при ходе команды нет", async () => {
      for (const [format_wait, shown] of [["article", true], ["team", false]] as const) {
        const get = vi.fn().mockResolvedValue({ ...waits, format_wait });
        const view = render(<ApiProvider api={{ me: async () => site, getPublishConnection: get } as unknown as Api}><SessionProvider><MemoryRouter><Line /></MemoryRouter></SessionProvider></ApiProvider>);
        await waitFor(() => expect(get).toHaveBeenCalled());
        await act(async () => undefined);
        expect(view.container.textContent).toBe(shown ? "Требуется ваше действие Доступ есть, но статьи сами пока не выйдут.Что сделать" : "");
        view.unmount();
      }
    });

    it.each([["article", /нет ни одной статьи/], ["confirm", /владелец кабинета подтвердит/]] as const)("сотруднику с разделом «Клиенты» при %s говорим то же, а не про карточку клиента", async (format_wait, want) => {
      await show({ ...site, admin_sections: ["clients"], platform_role: "admin" } as Me, "/connect?step=access", { ...calls, getPublishConnection: vi.fn().mockResolvedValue({ ...waits, format_wait }) });
      await waitFor(() => expect(document.querySelector("[data-status-text]")?.textContent).toMatch(want));
      expect(document.querySelector("[data-status-text]")!.textContent).not.toMatch(/карточка клиента/);
    });
  });

  it("PR сливает владелец или публикатор выключен: «Подключено» с причиной, выход статей не обещаем", async () => {
    await show(meWith("static", "path", "https://ventprom.example/blog/"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "connected", kind: "repo", reason: null, fix: null, publisher: "off", merge: "manual", checkable: true })),
    });
    expect(await screen.findByText("Подключено")).toBeTruthy();
    const text = visibleText();
    expect(text).toMatch(/когда вы его сливаете/);
    expect(text).toMatch(/на нашей стороне сейчас не запущена/);
    expect(text).not.toContain("Автопубликация доступна");
  });

  it("Тильда без нашей учетки: причина и главная кнопка «Подключить блог на поддомене», а не тупик и не молчаливая «Ручная публикация»", async () => {
    const api = await show(meWith("tilda", "path", "https://ventprom.example/blog/"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "manual", reason: "manual_section", fix: null, blog_place: "path", blog_url: "https://ventprom.example/blog/", tilda_ready: false })),
    });
    expect(await screen.findByText("Автопубликация не подключена")).toBeTruthy();
    expect(visibleText()).toMatch(/учетная запись Echo AI для Тильды еще не включена/);
    expect(visibleText()).not.toContain("Ручная публикация");
    expect(screen.queryByRole("button", { name: "Подключить блог Тильды" })).toBeNull();
    await userEvent.click(await screen.findByRole("button", { name: "Подключить блог на поддомене" }));
    // открыть шаг не значит ответить: до «Подключить блог» ничего не сохраняем, ответ уходит вместе с блогом
    expect(await screen.findByRole("button", { name: "Подключить блог" })).toBeTruthy();
    expect(api.saveBlogPlace).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Подключить блог" }));
    await waitFor(() => expect(api.saveBlog).toHaveBeenCalledWith(expect.objectContaining({ host: "blog.ventprom.example", place: "subdomain" })));
    expect(document.querySelector("[data-tilda-panel]")).toBeNull();
    // ручная публикация осталась в дополнительных способах
    expect(document.querySelector("[data-blog-more] [data-manual-publishing]")).toBeTruthy();
  });

  it("Тильда без нашей учетки, блог найден, ответа нет: открытие шага ничего не сохраняет (№1206)", async () => {
    const tildaProbe: SiteProbe = { ...astroProbe, engine: "tilda", generator: undefined };
    const api = await show(meWith("tilda", null), "/connect?step=access", {
      getProbe: vi.fn().mockResolvedValue(tildaProbe),
      getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "action_required", tilda_ready: false })),
    });
    expect(await screen.findByText(/Мы нашли блог на вашем сайте, но публиковать в Тильду/)).toBeTruthy();
    await userEvent.click(await screen.findByRole("button", { name: "Подключить блог на поддомене" }));
    expect(await screen.findByRole("button", { name: "Подключить блог" })).toBeTruthy();
    expect(api.saveBlogPlace).not.toHaveBeenCalled();
  });

  /** Сайт на адресе платформы: своего домена нет. */
  const at = (url: string, engine: Engine, place: BlogPlace | null = null): Me => {
    const m = meWith(engine, place);
    return { ...m, site: { ...m.site!, url } };
  };
  const noDns = /поддомен(?! на таком адресе)[а-я]*, например|CNAME|запис[ьи] домена|Как подключить блог на поддомене/;

  it("Тильда на client.tilda.ws без нашей учетки: причина до нажатия, «Подключить позже», шагов про записи домена нет (№1206)", async () => {
    const api = await show(at("https://ventprom.tilda.ws", "tilda"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ tilda_ready: false })),
    });
    expect(await screen.findByText(/своего домена у него нет/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Подключить позже" }).className).toContain("primary");
    for (const name of ["Подключить блог на поддомене", "Подключить блог", "Передать задачу ИИ-агенту", "Инструкция для разработчика"]) expect(screen.queryByRole("button", { name })).toBeNull();
    expect(document.body.textContent).not.toMatch(noDns);
    expect(screen.queryByRole("radio", { name: /На поддомене/ })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Подключить позже" }));
    expect(api.saveBlogPlace).not.toHaveBeenCalled();
  });

  it("там же с ответом «в разделе сайта»: сервер говорит manual, причина на экране остается", async () => {
    await show(at("https://ventprom.tilda.ws", "tilda", "path"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "manual", reason: "manual_section", fix: null, blog_place: "path", tilda_ready: false })),
    });
    expect(await screen.findByText("Автопубликация не подключена")).toBeTruthy();
    expect(screen.getAllByText(/своего домена у него нет/)).toHaveLength(1);
  });

  it("работает WordPress, а не блог: про блог на поддомене не говорим, даже если ответ «блога нет»", async () => {
    await show(meWith("wordpress", "none"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "connected", kind: "wordpress", reason: null, fix: null, blog_place: "none" })),
    });
    expect((await screen.findByText(/Статьи выходят:/)).textContent).toContain("блога на сайте пока нет");
  });

  it("раздел для статей виден сразу при подключенном WordPress, «Проверить подключение» перечитывает список", async () => {
    const access = { status: "connected", version: "v1", section: { source: "auto", id: 7, name: "Статьи" }, sections: [{ id: 7, name: "Статьи", count: 43 }] };
    const live = pc({ state: "connected", kind: "wordpress", reason: null, fix: null, checkable: true });
    const getWordPressAccess = vi.fn().mockResolvedValue(access);
    await show(meWith("wordpress", null), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(live),
      checkPublishConnection: vi.fn().mockResolvedValue({ ...live, check: { ran: true, kind: "wordpress", error: null, problem: null } }),
      getWordPressAccess,
    });
    const field = await screen.findByLabelText("Раздел для статей");
    expect(field.closest("details")).toBeNull();
    getWordPressAccess.mockResolvedValue({ ...access, sections: [...access.sections, { id: 9, name: "Новости", count: 1 }] });
    await userEvent.click(screen.getByRole("button", { name: "Проверить подключение" }));
    expect(await screen.findByRole("option", { name: "Новости (1)" })).toBeTruthy();
  });

  it("WordPress не подключен: раздела нет", async () => {
    await show(meWith("wordpress", null), "/connect?step=access", { getPublishConnection: vi.fn().mockResolvedValue(pc({ kind: "wordpress", reason: "no_access", fix: "no_access" })) });
    await screen.findByRole("heading", { name: "Подключение блога" });
    expect(screen.queryByLabelText("Раздел для статей")).toBeNull();
  });

  it("там же с сохраненным «блога нет»: поддомен не предлагаем, ответ можно убрать", async () => {
    const api = await show(at("https://ventprom.tilda.ws", "tilda", "none"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ fix: "dns_pending", blog_place: "none", tilda_ready: false })),
    });
    expect(await screen.findByText(/своего домена у него нет/)).toBeTruthy();
    expect(document.body.textContent).not.toMatch(noDns);
    expect(screen.queryByRole("heading", { name: "Блог на вашем поддомене" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Убрать ответ" }));
    expect(api.saveBlogPlace).toHaveBeenCalledWith(null, null);
  });

  it.each([["Тильда", { tilda_connected: true }], ["репозиторий", { repo_kept: true }]])("канал уже подключен (%s): «Убрать ответ» остановил бы публикацию, кнопки нет (№1206)", async (_name, field) => {
    const m = at("https://ventprom.example", "tilda", "path");
    await show({ ...m, site: { ...m.site!, ...field } }, "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ blog_place: "path", tilda_ready: true })),
    });
    expect(await screen.findByRole("button", { name: "Изменить" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Убрать ответ" })).toBeNull();
  });

  it("Тильда на client.tilda.ws с нашей учеткой: подключаем саму Тильду, прежнее «блога нет» убираем", async () => {
    const api = await show(at("https://ventprom.tilda.ws", "tilda", "none"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ blog_place: "none", tilda_ready: true })),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Подключить блог Тильды" }));
    await waitFor(() => expect(api.saveBlogPlace).toHaveBeenCalledWith(null));
  });

  it("GitHub Pages на name.github.io: подключаем репозиторий, ответ «блога нет» сервер бы не принял, убираем его", async () => {
    const api = await show(at("https://ventprom.github.io", "static", "none"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ blog_place: "none" })),
    });
    const main = await screen.findByRole("button", { name: "Подключить через GitHub" });
    expect(screen.queryByRole("button", { name: "Подключить блог на поддомене" })).toBeNull();
    expect(document.body.textContent).not.toMatch(noDns);
    await userEvent.click(main);
    await waitFor(() => expect(api.saveBlogPlace).toHaveBeenCalledWith(null));
    expect(await screen.findByRole("heading", { name: "Доступ к репозиторию сайта" })).toBeTruthy();
  });

  it("сайт заведен по адресу и еще не проверен: кабинет сам узнает Тильду, вручную выбирать не нужно (отчет TERO)", async () => {
    let done = (_: SiteProbe) => {};
    const probeSite = vi.fn(() => new Promise<SiteProbe>((resolve) => { done = resolve; }));
    const api = await show(meWith("unknown", null), "/connect?step=access", {
      probeSite,
      getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "action_required", tilda_ready: false })),
    });
    await screen.findByText(/Смотрим, на чем сделан сайт/);
    done({ ...astroProbe, engine: "tilda", generator: undefined });
    await screen.findByRole("button", { name: "Подключить блог на поддомене" });
    expect(screen.queryByText(/Смотрим, на чем сделан сайт/)).toBeNull();
    expect(document.querySelector("[data-blog-connect] > [data-engine-chooser]")).toBeNull();
    expect(api.saveSite).not.toHaveBeenCalled();
    expect(probeSite).toHaveBeenCalledTimes(1); // проба одна
  });

  it("режим поддержки: сайт клиента сами не проверяем", async () => {
    const probeSite = vi.fn();
    await show({ ...meWith("unknown", null), support: { expires_at: "2027-01-01T00:00:00Z" } } as Me, "/connect?step=access", {
      probeSite,
      getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "action_required", tilda_ready: false })),
    });
    await act(() => new Promise((done) => setTimeout(done, 20)));
    expect(document.querySelector("[data-blog-connect]")).toBeTruthy();
    expect(probeSite).not.toHaveBeenCalled();
  });

  it("как echo-ai.tech 18.12: движок «не знаю», блог найден: причина, выбор движка, после «Сайт из репозитория GitHub» главное действие GitHub", async () => {
    const unknownProbe: SiteProbe = { ...astroProbe, engine: "unknown", generator: undefined };
    const me1 = meWith("unknown", null);
    const me2 = meWith("static", null);
    const meFn = vi.fn().mockResolvedValueOnce(me1).mockResolvedValue(me2);
    const write = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText: write }, configurable: true });
    const api = await show(me1, "/connect?step=access", {
      me: meFn,
      getProbe: vi.fn().mockResolvedValue(unknownProbe),
      getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "manual", reason: "manual_section", fix: null })),
      saveSite: vi.fn().mockResolvedValue(me2.site),
    });
    expect(await screen.findByText("Автопубликация не подключена")).toBeTruthy();
    expect(screen.getByText(/не знаем, на чем сделан сайт/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Проверить подключение" })).toBeNull();
    const chooser = document.querySelector("[data-engine-chooser]") as HTMLElement;
    await userEvent.click(within(chooser).getByRole("button", { name: "Сайт из репозитория GitHub" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ engine: "static" })));
    const main = await screen.findByRole("button", { name: "Подключить через GitHub" });
    expect(main.className).toContain("primary");
    // задание агенту теперь знает движок и способ
    await userEvent.click(screen.getByRole("button", { name: "Передать задачу ИИ-агенту" }));
    await waitFor(() => expect(write).toHaveBeenCalled());
    const copied = String(write.mock.calls[0][0]);
    expect(copied).toContain("- движок: статический сайт, собирается из файлов");
    expect(copied).toContain("- способ: репозиторий сайта на GitHub через приложение Echo AI");
    expect(copied).toContain("движок подтвердил владелец сайта");
    expect(copied).not.toMatch(/не определен|не выбран/);
  });

  it.each([
    ["error", { state: "error", kind: "repo", reason: "needs_attention", fix: "app_removed" }, "Ошибка подключения", /установите его заново/i],
    ["team_pending", { state: "team_pending", kind: "repo", reason: "format_pending", fix: null }, "Доступ предоставлен", /От вас ничего не нужно/],
    ["dns_pending", { state: "action_required", kind: "blog", reason: "no_access", fix: "dns_pending" }, "Требуется ваше действие", /Добавьте запись домена/],
  ] as const)("статус %s: однозначный заголовок и что сделать", async (_n, over, title, text) => {
    await show(meWith("static", "path", "https://ventprom.example/blog/"), "/connect?step=access", { getPublishConnection: vi.fn().mockResolvedValue(pc(over as Partial<PublishConnection>)) });
    expect(await screen.findByText(title)).toBeTruthy();
    expect(screen.getByText(text)).toBeTruthy();
  });

  // раунд 9 №1206: владение подтверждено, а адрес не откроется
  const readyBlog = (problems: string[]) =>
    blogView({
      configured: true, enabled: true, state: "ready", host: "blog.ventprom.example",
      records: { a: { type: "A", name: "blog.ventprom.example", value: "1.2.3.4" }, txt: { type: "TXT", name: "_echo.blog.ventprom.example", value: "t" }, cname: { type: "CNAME", name: "blog.ventprom.example", value: "x.b.echo-ai.tech" } },
      ownership: { verified: true, verified_at: "2026-12-16T10:00:00Z", method: "cname" },
      dns: { status: problems.length ? "problem" : "ok", checked_at: "2026-12-16T10:00:00Z", problems },
    });
  const on = { state: "connected", reason: null, fix: null, checkable: true, publisher: "on" } as const;
  const success = /Автопубликация доступна|будут выходить на сайте сами|доступ работает|Подключено|Блог подключен/;

  it("запись домена не дает блогу открыться: помеха видна без раскрытия, слов об успехе нет ни сразу, ни после проверки", async () => {
    const bad = pc({ ...on, state: "error", fix: "blog_dns" });
    const api = await show(meWith("tilda"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(bad),
      checkPublishConnection: vi.fn().mockResolvedValue({ ...bad, check: { ran: true, kind: "blog", error: null, problem: null } }),
      getBlog: vi.fn().mockResolvedValue(readyBlog(["caa_critical"])),
    });
    await waitFor(() => expect(visibleText()).toMatch(/блогу не выдадут защищенное соединение/));
    expect(visibleText()).toContain("Блог не откроется");
    expect(screen.getAllByRole("heading", { name: "Блог на вашем поддомене" })).toHaveLength(1);
    // домен уже подтвержден: подключать заново не предлагаем
    expect(document.querySelector("[data-auto]")).toBeNull();
    expect(document.body.textContent).not.toMatch(success);
    vi.mocked(api.getBlog).mockResolvedValue(readyBlog(["aaaa_present"]));
    await userEvent.click(screen.getByRole("button", { name: "Проверить подключение" }));
    expect(await screen.findByText(/помеха осталась/)).toBeTruthy();
    // карточка перечитана: прежней помехи уже нет
    await waitFor(() => expect(visibleText()).not.toMatch(/блогу не выдадут защищенное соединение/));
    expect(document.body.textContent).not.toMatch(success);
  });

  it("помеха на нашей стороне: «Настраиваем мы», действий от клиента не требуем", async () => {
    await show(meWith("tilda"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ ...on, state: "team_pending", reason: "blog_address" })),
      getBlog: vi.fn().mockResolvedValue(readyBlog(["target_caa_blocks"])),
    });
    expect(await screen.findByText("Настраиваем мы")).toBeTruthy();
    await waitFor(() => expect(visibleText()).toMatch(/не готов выпуск защищенного соединения/));
    expect(visibleText()).not.toMatch(/добавьте одну запись|Требуется ваше действие/);
    expect(document.body.textContent).not.toMatch(success);
  });

  it("«Проверить запись» в карточке нашла помеху: статус над ней перечитан, «Автопубликация доступна» не остается", async () => {
    const getPublishConnection = vi.fn().mockResolvedValue(pc(on));
    await show(meWith("tilda"), "/connect?step=access", {
      getPublishConnection,
      getBlog: vi.fn().mockResolvedValue(readyBlog([])),
      checkBlog: vi.fn().mockResolvedValue(readyBlog(["caa_critical"])),
    });
    expect(await screen.findByText("Автопубликация доступна")).toBeTruthy();
    getPublishConnection.mockResolvedValue(pc({ ...on, state: "error", fix: "blog_dns" }));
    await userEvent.click(await screen.findByRole("button", { name: "Проверить запись", hidden: true }));
    expect(await screen.findByText("Блог не откроется")).toBeTruthy();
    expect(screen.queryByText("Автопубликация доступна")).toBeNull();
  });

  it("WordPress: «Разрешить доступ на сайте» открывает разрешение доступа WordPress", async () => {
    await show(meWith("wordpress", null), "/connect?step=access");
    await userEvent.click(await screen.findByRole("button", { name: "Разрешить доступ на сайте" }));
    expect(await screen.findByRole("heading", { name: /Доступ к сайту на WordPress/ })).toBeTruthy();
  });

  it("блог на поддомене: «Подключить блог на поддомене» открывает карточку блога с записью домена", async () => {
    await show(meWith("tilda", "subdomain"), "/connect?step=access");
    await userEvent.click(await screen.findByRole("button", { name: "Подключить блог на поддомене" }));
    expect(await screen.findByRole("heading", { name: "Блог на вашем поддомене" })).toBeTruthy();
  });

  it("раздел сайта на Битриксе: сами не ставим, первым идет «Передать задачу ИИ-агенту»", async () => {
    await show(meWith("bitrix", "path", "https://ventprom.example/blog/"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "manual", reason: "manual_section", fix: null })),
    });
    await screen.findByText("Автопубликация не подключена");
    expect(screen.getByText(/1С-Битрикс/)).toBeTruthy();
    expect(document.querySelector("[data-auto]")).toBeNull();
    expect(screen.getByRole("button", { name: "Передать задачу ИИ-агенту" }).className).toContain("primary");
  });

  it("не владелец видит статус без кнопок («Настройки»)", async () => {
    const me = { ...meWith("static", "path", "https://ventprom.example/blog/"), membership_role: "member" as const };
    const api = { me: vi.fn(async () => me), getProbe: vi.fn().mockResolvedValue(null), getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "manual" })), getRepoAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, consent_version: "v" }), getBlog: vi.fn().mockResolvedValue(blogView()) };
    function Only() {
      const { state } = useSession();
      return state.status === "ready" ? <BlogConnect /> : null;
    }
    render(
      <ApiProvider api={api as unknown as Api}>
        <SessionProvider>
          <MemoryRouter>
            <Only />
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    await screen.findByText("Подключает блог владелец кабинета.");
    expect(await screen.findByText("Автопубликация не подключена")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Передать задачу ИИ-агенту" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Проверить подключение" })).toBeNull();
  });

  it("полоса помощника подписывает шаг «Блог»", async () => {
    await show(meWith("tilda"), "/connect?step=access&guided=1");
    const bar = await screen.findByRole("list", { name: "Шаги подключения" });
    expect(within(bar).getByRole("button", { name: /^Блог/ })).toBeTruthy();
  });

  it("ответ «где выходят статьи» и прочие способы свернуты в «Другие способы и настройки»", async () => {
    await show(meWith("unknown", null), "/connect?step=access");
    await screen.findByRole("heading", { name: "Подключение блога" });
    const more = document.querySelector("[data-blog-more]") as HTMLDetailsElement;
    expect(more.open).toBe(false);
    expect(within(more).getByRole("group", { name: "Где будут выходить статьи?" })).toBeTruthy();
  });
});

describe("начатый блог на поддомене: запись домена не прячется (Issue #1778)", () => {
  it("вернулись на шаг: запись открыта сразу, «Подключить блог на поддомене» заново не предлагаем", async () => {
    const waits = pc({ fix: "dns_pending", reason: "no_access", blog_place: "subdomain" });
    const records = { cname: { type: "CNAME", name: "blog.ventprom.example", value: "x.b.echo-ai.tech." }, a: { type: "A", name: "blog.ventprom.example", value: "192.0.2.1" }, txt: { type: "TXT", name: "_echo.blog.ventprom.example", value: "y" } };
    await show(meWith("tilda"), "/connect?step=access", { getPublishConnection: vi.fn().mockResolvedValue(waits), getBlog: vi.fn().mockResolvedValue(blogView({ configured: true, enabled: true, state: "unverified", host: "blog.ventprom.example", records })) });
    // запись переезжает из свернутого блока наверх эффектом после ответа сервера
    await waitFor(() => expect(screen.getByText("x.b.echo-ai.tech.").closest("[data-blog-more]")).toBeNull());
    expect(screen.queryByRole("button", { name: "Подключить блог на поддомене" })).toBeNull();
  });

  it("ждем запись домена: кнопка проверки одна, «Проверить запись»", async () => {
    const waits = pc({ fix: "dns_pending", reason: "no_access", blog_place: "subdomain", checkable: true });
    const records = { cname: { type: "CNAME", name: "blog.ventprom.example", value: "x.b.echo-ai.tech." }, a: { type: "A", name: "blog.ventprom.example", value: "192.0.2.1" }, txt: { type: "TXT", name: "_echo.blog.ventprom.example", value: "y" } };
    await show(meWith("tilda"), "/connect?step=access", { getPublishConnection: vi.fn().mockResolvedValue(waits), getBlog: vi.fn().mockResolvedValue(blogView({ configured: true, enabled: true, state: "unverified", host: "blog.ventprom.example", records })) });
    expect(await screen.findByRole("button", { name: "Проверить запись" })).toBeTruthy();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Проверить подключение" })).toBeNull());
  });

  it("запись домена ждет, а задача передана помощнику: кнопка, которую называет статус, на месте", async () => {
    const waits = pc({ state: "developer_pending", handoff: "developer", fix: "dns_pending", reason: "no_access", blog_place: "subdomain", checkable: true });
    await show(meWith("tilda"), "/connect?step=access", { getPublishConnection: vi.fn().mockResolvedValue(waits) });
    expect(await screen.findByText(/Когда он закончит, нажмите «Проверить подключение»/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Проверить подключение" })).toBeTruthy();
  });
});

describe("проход глазами клиента 29.12", () => {
  it("«Не знаю», на чем сайт: предлагаем блог на поддомене, движок не выдумываем", async () => {
    const saveSite = vi.fn();
    const saveBlog = vi.fn().mockResolvedValue(blogView({ configured: true, enabled: true, state: "unverified", host: "blog.ventprom.example" }));
    await show(meWith("unknown", null), "/connect?step=access&guided=1", { saveSite, saveBlog });
    await userEvent.click(await screen.findByRole("button", { name: "Не знаю" }));
    expect(await screen.findByText(/Блог будет на поддомене/)).toBeTruthy();
    await userEvent.click(await screen.findByRole("button", { name: "Подключить блог" }));
    await waitFor(() => expect(saveBlog).toHaveBeenCalledWith(expect.objectContaining({ host: "blog.ventprom.example", place: "subdomain" })));
    expect(saveSite).not.toHaveBeenCalled();
  });

  it("на адресе платформы поддомена нет: «Не знаю» не предлагаем", async () => {
    const me = meWith("unknown", null);
    await show({ ...me, site: { ...me.site!, url: "https://ventprom.github.io" } }, "/connect?step=access&guided=1");
    expect(await screen.findByRole("button", { name: "WordPress" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Не знаю" })).toBeNull();
  });

  it.each([pc(), pc({ kind: "repo", state: "team_pending", reason: "format_pending", fix: null, format_wait: "article" }), pc({ fix: "blog_dns", reason: "blog_dns" })])("клиенту, чей сайт ведет сотрудник, не пишем «требуется ваше действие» (%#)", async (now) => {
    function Blog() {
      return useSession().state.status === "ready" ? <BlogConnect /> : null;
    }
    const seat: Me = { ...meWith("wordpress"), membership_role: "member", decides: true };
    const api = { me: vi.fn(async () => seat), getProbe: vi.fn().mockResolvedValue(null), getPublishConnection: vi.fn().mockResolvedValue(now), getSiteEdit: vi.fn().mockResolvedValue({ old: { open: false } }), getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }), getRepoAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, consent_version: "v" }), getBlog: vi.fn().mockResolvedValue(blogView()) };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Blog /></MemoryRouter></SessionProvider></ApiProvider>);
    expect(await screen.findByText("Блог подключает и настраивает ваш менеджер Echo AI, от вас ничего не нужно.")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/Требуется ваше действие|Нажмите кнопку|Опубликуйте одну|владелец кабинета/);
  });
});
