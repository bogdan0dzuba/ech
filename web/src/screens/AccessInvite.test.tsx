import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AccessInvite, { endedText, googleNotes, invitationMessage, senderLine, siteDomain, stateText } from "./AccessInvite";
import { onSetupChanged, setupChanged } from "../siteSetup";
import { setActiveProject } from "../api/project";
import { ApiRequestError } from "../api/types";

const mocks = vi.hoisted(() => ({
  me: { client: { id: "p1" }, platform_role: "admin", admin_sections: ["clients"], user: { id: "u1", display_name: "Дарья", yandex_login: "darya-k", email: null, yandex_linked: true }, site: { url: "https://www.example.com/path", engine: "unknown" }, membership_role: "owner", support: null as null | object },
  refreshQuiet: vi.fn().mockResolvedValue(true),
  api: {
    getAccessLink: vi.fn(),
    issueAccessLink: vi.fn(),
    revokeAccessLink: vi.fn(),
    getSiteSetup: vi.fn(),
  },
}));
vi.mock("../auth/session", () => ({ useMe: () => mocks.me, useSession: () => ({ refreshQuiet: mocks.refreshQuiet }) }));
vi.mock("../api/context", () => ({ useApi: () => mocks.api }));

const reasons = { yandex: null, google: null };
const empty = { id: null as string | null, active: false, domain: "www.example.com", yandex: "missing" as const, google: "missing" as const, reasons, expires_at: null };
const issued = { ...empty, id: "a", active: true, yandex: "pending" as const, google: "waiting" as const, expires_at: "2030-01-01T00:00:00Z", url: "https://api.echo-ai.tech/access-link#token" };
const draw = (at = "/connect") => render(<MemoryRouter initialEntries={[at]}><AccessInvite /></MemoryRouter>);

beforeEach(() => {
  vi.clearAllMocks();
  mocks.me.client.id = "p1";
  mocks.me.platform_role = "admin";
  mocks.me.admin_sections = ["clients"];
  mocks.me.membership_role = "owner";
  mocks.me.support = null;
  setActiveProject("p1");
  mocks.api.getAccessLink.mockResolvedValue(empty);
  mocks.api.issueAccessLink.mockResolvedValue(issued);
  mocks.api.revokeAccessLink.mockResolvedValue(empty);
  mocks.api.getSiteSetup.mockResolvedValue(null);
});
afterEach(() => { cleanup(); setActiveProject(null); vi.useRealTimers(); });

describe("«Запросить доступы» (Issue #1206)", () => {
  it.each([["client", [], true], ["admin", ["clients"], false], ["admin", [], false], ["super_admin", [], false]])("роль %s, разделы %j: клиент знает, что о нем увидит получатель ссылки", async (role, sections, told) => {
    mocks.me.platform_role = role;
    mocks.me.admin_sections = sections;
    draw();
    await screen.findByRole("button", { name: "Запросить доступы" });
    expect(screen.queryByText(/кто просит доступ: ваша почта или логин с маской и название проекта\. Название, которое совпадает с вашим именем или логином либо содержит почту, не покажем/) !== null).toBe(told);
  });

  it("домен берется как есть, опасные адреса не принимаются", () => {
    expect(siteDomain("https://www.example.com/path")).toBe("www.example.com");
    expect(siteDomain("javascript:alert(1)")).toBeNull();
    expect(siteDomain("https://user@example.com")).toBeNull();
    expect(invitationMessage("Это Дарья из Echo AI.", "example.com", issued.url, "https://g.test/")).toMatch(/\nhttps:\/\/api\.echo-ai\.tech\/access-link#token\n[^]*\nhttps:\/\/g\.test\/$/);
  });

  const setupOf = (channel: string) => ({ site: "https://www.example.com", status: "active", held: false, channel, steps: {}, needs: [], values: {}, offer: { version: "1", actions: [] }, consent: null });
  const guideLink = () => document.querySelector<HTMLAnchorElement>("[data-connect-guide] a[target=_blank]")?.href;
  const G = "https://echo-ai.tech/podklyuchenie/";

  it.each([
    ["wordpress", "wordpress/", /^Сайт на WordPress\./],
    ["tilda", "tilda/", /^Сайт на Тильде\./],
    ["bitrix", "drugoy/", /^Сайт на Битриксе\./],
    ["static", "drugoy/", /^Сайт собран из файлов\./],
    ["repo", "drugoy/", /^Сайт из репозитория GitHub\./],
    ["other", "drugoy/", /^Не знаем, на чем сделан сайт, инструкция общая\. Знаете: укажите\./],
  ])("тип сайта %s: своя инструкция на экране и в сообщении клиенту", async (channel, page, text) => {
    mocks.api.getSiteSetup.mockResolvedValue(setupOf(channel));
    draw();
    await waitFor(() => expect(guideLink()).toBe(G + page));
    expect(document.querySelector("[data-connect-guide] span")!.textContent).toMatch(text);
    fireEvent.click(screen.getByRole("button", { name: "Запросить доступы" }));
    fireEvent.click(await screen.findByText("Текст сообщения"));
    expect((screen.getByLabelText("Сообщение клиенту") as HTMLTextAreaElement).value).toMatch(new RegExp(`access-link#token\\n[^]*${page}$`));
  });

  it("тип сайта не забывается, когда кнопка запустила настройку", async () => {
    mocks.api.getSiteSetup.mockResolvedValue({ ...setupOf("wordpress"), status: "off" });
    draw();
    await waitFor(() => expect(guideLink()).toBe(G + "wordpress/"));
    fireEvent.click(screen.getByRole("button", { name: "Запросить доступы" }));
    await screen.findByText(/^Ссылка готова/);
    expect(guideLink()).toBe(G + "wordpress/");
  });

  it.each([["unknown", "drugoy/", /^Не знаем/], ["other", "drugoy/", /^Сайт на другом движке\./], ["wordpress", "wordpress/", /^Сайт на WordPress\./]])("настройка не прочиталась, у сайта записано %s", async (engine, page, text) => {
    const site = mocks.me.site as { url: string; engine?: string };
    const before = site.engine;
    site.engine = engine;
    try {
      mocks.api.getSiteSetup.mockRejectedValue(new Error("сеть"));
      draw();
      await waitFor(() => expect(guideLink()).toBe(G + page));
      expect(document.querySelector("[data-connect-guide] span")!.textContent).toMatch(text);
    } finally {
      site.engine = before;
    }
  });

  it("сайт осмотрели после открытия экрана: инструкция меняется на нужную", async () => {
    let done: (v: unknown) => void = () => undefined;
    Object.assign(mocks.api, { getProbe: vi.fn().mockResolvedValue(null), probeSite: vi.fn(() => new Promise((ok) => { done = ok; })) });
    try {
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("other"));
      draw();
      await screen.findByText(/^Проверяем сайт, обычно до полуминуты/);
      expect(guideLink()).toBeUndefined(); // пока не знаем, чужую инструкцию не предлагаем
      await waitFor(() => expect(screen.getByRole("button", { name: "Запросить доступы" })).toHaveProperty("disabled", false));
      fireEvent.click(screen.getByRole("button", { name: "Запросить доступы" }));
      await screen.findByText(/^Ссылка готова/); // ссылку выдаем сразу, сообщение с инструкцией после проверки
      const message = () => ["Скопировать сообщение", "Текст сообщения"].map((name) => (screen.getByRole("button", { name }) as HTMLButtonElement).disabled);
      expect(message()).toEqual([true, true]);
      let read: (v: unknown) => void = () => undefined;
      mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined });
      mocks.api.getSiteSetup.mockReturnValue(new Promise((ok) => { read = ok; }));
      done({});
      await waitFor(() => expect(screen.queryByText(/^Проверяем сайт/)).toBeNull());
      expect(guideLink()).toBeUndefined(); // сайт осмотрен, а тип еще не перечитан
      expect(message()).toEqual([true, true]);
      read(setupOf("tilda"));
      await waitFor(() => expect(guideLink()).toBe(G + "tilda/"));
      expect(message()).toEqual([false, false]);
    } finally {
      for (const k of ["getProbe", "probeSite"]) delete (mocks.api as Record<string, unknown>)[k];
    }
  });

  describe("тип сайта, когда его смотрят не здесь", () => {
    const probe = (minutes = 0) => ({ url: "https://www.example.com", status: "ok", checked_at: new Date(Date.now() - minutes * 60_000).toISOString() });
    const busy = () => new ApiRequestError("rate_limited", 429);
    const use = (getProbe: unknown, probeSite: unknown) => Object.assign(mocks.api, { getProbe, probeSite });
    const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;
    const site = mocks.me.site as { url: string; engine: string };
    beforeEach(() => vi.useFakeTimers());
    afterEach(() => {
      Object.assign(site, { url: "https://www.example.com/path", engine: "unknown" });
      for (const k of ["getProbe", "probeSite"]) delete (mocks.api as Record<string, unknown>)[k];
    });
    const issue = async () => {
      fireEvent.click(button("Запросить доступы"));
      mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined });
      await tick(0);
    };

    it("страницу обновили во время осмотра: ждем его и отдаем нужную инструкцию", async () => {
      const getProbe = vi.fn().mockResolvedValue(null), probeSite = vi.fn().mockRejectedValue(busy());
      use(getProbe, probeSite);
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("other"));
      draw();
      await tick(0);
      await issue();
      await tick(20_000);
      expect([guideLink(), button("Скопировать сообщение").disabled, button("Текст сообщения").disabled]).toEqual([undefined, true, true]);
      getProbe.mockResolvedValue(probe());
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("tilda"));
      await tick(3000);
      expect([guideLink(), button("Скопировать сообщение").disabled]).toEqual([G + "tilda/", false]);
      expect(probeSite).toHaveBeenCalledTimes(1);
      const asked = getProbe.mock.calls.length;
      await tick(60_000);
      expect(getProbe.mock.calls.length).toBe(asked); // дождались, больше не спрашиваем
    });

    it("осмотр так и не закончился: через 45 секунд читаем настройку последний раз и отдаем что есть", async () => {
      use(vi.fn().mockResolvedValue({ ...probe(30), status: "no_data" }), // прежняя неудачная: это не ответ
        vi.fn().mockRejectedValue(busy()));
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("other"));
      draw();
      await tick(40_000);
      expect(guideLink()).toBeUndefined();
      const read = mocks.api.getSiteSetup.mock.calls.length;
      await tick(6000);
      expect([guideLink(), mocks.api.getSiteSetup.mock.calls.length]).toEqual([G + "drugoy/", read + 1]);
    });

    it("сбой чтения и проба другого адреса ожидание не прерывают", async () => {
      const getProbe = vi.fn().mockResolvedValueOnce(null).mockRejectedValueOnce(new Error("сеть")).mockResolvedValue({ ...probe(), url: "https://other.example" });
      use(getProbe, vi.fn().mockRejectedValue(busy()));
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("other"));
      draw();
      await tick(9000);
      expect([guideLink(), getProbe.mock.calls.length]).toEqual([undefined, 4]);
      getProbe.mockResolvedValue(probe());
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("tilda"));
      await tick(3000);
      expect(guideLink()).toBe(G + "tilda/");
    });

    it("отказ был из-за пробы прежнего адреса: после ожидания смотрим сайт сами", async () => {
      const probeSite = vi.fn().mockRejectedValueOnce(busy()).mockResolvedValue({});
      use(vi.fn().mockResolvedValue(null), probeSite);
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("other"));
      draw();
      await tick(40_000);
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("wordpress"));
      expect(probeSite).toHaveBeenCalledTimes(1);
      await tick(6000);
      expect([guideLink(), probeSite.mock.calls.length]).toEqual([G + "wordpress/", 2]);
    });

    it("чтение пробы зависло: через 45 секунд сообщение все равно отдаем", async () => {
      use(vi.fn().mockResolvedValueOnce(null).mockReturnValue(new Promise(() => undefined)), vi.fn().mockRejectedValue(busy()));
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("other"));
      draw();
      await tick(40_000);
      expect(guideLink()).toBeUndefined();
      await tick(6000);
      expect(guideLink()).toBe(G + "drugoy/");
    });

    it("клиенту сайт не смотрим и сообщение не держим", async () => {
      const getProbe = vi.fn();
      use(getProbe, vi.fn());
      mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined });
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("tilda"));
      render(<MemoryRouter><AccessInvite onlyActive /></MemoryRouter>);
      await tick(0);
      expect(guideLink()).toBe(G + "tilda/");
      expect(getProbe).not.toHaveBeenCalled();
    });

    it("ушли с экрана: опрос прекращен, а проба не уходит в другой проект", async () => {
      const getProbe = vi.fn().mockResolvedValue(null), probeSite = vi.fn().mockRejectedValue(busy());
      use(getProbe, probeSite);
      const { unmount } = draw();
      await tick(4000);
      unmount();
      const asked = getProbe.mock.calls.length;
      await tick(30_000);
      expect([getProbe.mock.calls.length, probeSite.mock.calls.length]).toEqual([asked, 1]);
      let answer: (v: unknown) => void = () => undefined;
      getProbe.mockReturnValue(new Promise((ok) => { answer = ok; }));
      probeSite.mockClear();
      draw();
      await tick(0);
      setActiveProject("p2");
      answer(null);
      await tick(0);
      expect(probeSite).not.toHaveBeenCalled();
    });

    it("смотрели ли сайт, еще не знаем: инструкцию не предлагаем", async () => {
      let answer: (v: unknown) => void = () => undefined;
      use(vi.fn(() => new Promise((ok) => { answer = ok; })), vi.fn());
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("other"));
      draw();
      await tick(0);
      expect(guideLink()).toBeUndefined();
      answer(probe(5));
      await tick(0);
      expect(guideLink()).toBe(G + "drugoy/");
      expect(mocks.api.getSiteSetup).toHaveBeenCalledTimes(1); // проба давняя, настройка о ней знала
    });

    it("настройка читается: инструкции и сообщения еще нет", async () => {
      let read: (v: unknown) => void = () => undefined;
      use(vi.fn().mockResolvedValue(probe(5)), vi.fn());
      mocks.api.getSiteSetup.mockReturnValue(new Promise((ok) => { read = ok; }));
      draw();
      await tick(0);
      expect(guideLink()).toBeUndefined();
      read(setupOf("tilda"));
      await tick(0);
      expect(guideLink()).toBe(G + "tilda/");
    });

    it("проба закончилась секунду назад: настройку могли прочитать до нее, читаем еще раз", async () => {
      use(vi.fn().mockResolvedValue(probe()), vi.fn());
      mocks.api.getSiteSetup.mockResolvedValueOnce(setupOf("other")).mockResolvedValue(setupOf("tilda"));
      draw();
      await tick(0);
      expect(guideLink()).toBe(G + "tilda/");
    });

    it("адрес сменили в другой вкладке: второй осмотр снова держит сообщение и снова его отдает", async () => {
      const probeSite = vi.fn().mockResolvedValue({});
      use(vi.fn().mockResolvedValue(null), probeSite);
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("other"));
      const view = draw();
      await tick(0);
      await issue();
      fireEvent.click(button("Текст сообщения"));
      expect(screen.getByLabelText("Сообщение клиенту")).toBeTruthy();
      let done: (v: unknown) => void = () => undefined;
      probeSite.mockReturnValue(new Promise((ok) => { done = ok; }));
      site.url = "https://www.example.com/new";
      view.rerender(<MemoryRouter initialEntries={["/connect"]}><AccessInvite /></MemoryRouter>);
      await tick(0);
      expect([button("Скопировать сообщение").disabled, screen.queryByLabelText("Сообщение клиенту")]).toEqual([true, null]);
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("wordpress"));
      done({});
      await tick(0);
      expect([guideLink(), button("Скопировать сообщение").disabled]).toEqual([G + "wordpress/", false]);
    });

    it("движок сменили, а настройка не прочиталась: прежняя инструкция не остается", async () => {
      use(vi.fn().mockResolvedValue(probe(5)), vi.fn());
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("tilda"));
      const view = draw();
      await tick(0);
      expect(guideLink()).toBe(G + "tilda/");
      mocks.api.getSiteSetup.mockRejectedValue(new Error("сеть"));
      site.engine = "wordpress";
      view.rerender(<MemoryRouter initialEntries={["/connect"]}><AccessInvite /></MemoryRouter>);
      await tick(0);
      expect(guideLink()).toBe(G + "wordpress/");
    });
  });

  it("проверка сайта сорвалась: сообщение отдаем с общей инструкцией", async () => {
    Object.assign(mocks.api, { getProbe: vi.fn().mockResolvedValue(null), probeSite: vi.fn().mockRejectedValue(new Error("частота")) });
    try {
      mocks.api.getSiteSetup.mockResolvedValue(setupOf("other"));
      draw();
      await waitFor(() => expect(guideLink()).toBe(G + "drugoy/"));
    } finally {
      for (const k of ["getProbe", "probeSite"]) delete (mocks.api as Record<string, unknown>)[k];
    }
  });

  it("движок выбрали на этом же экране: инструкция меняется без перезагрузки", async () => {
    const site = mocks.me.site as { url: string; engine?: string };
    mocks.api.getSiteSetup.mockResolvedValue(setupOf("other"));
    const view = draw();
    await waitFor(() => expect(guideLink()).toBe(G + "drugoy/"));
    mocks.api.getSiteSetup.mockResolvedValue(setupOf("wordpress"));
    site.engine = "wordpress";
    try {
      view.rerender(<MemoryRouter initialEntries={["/connect"]}><AccessInvite /></MemoryRouter>);
      await waitFor(() => expect(guideLink()).toBe(G + "wordpress/"));
    } finally {
      site.engine = "unknown";
    }
  });

  it("«Скопировать инструкцию» копирует только ее; ссылки клиента еще нет, это не ошибка", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    mocks.api.getSiteSetup.mockResolvedValue(setupOf("tilda"));
    draw();
    await waitFor(() => expect(guideLink()).toBe(G + "tilda/"));
    fireEvent.click(screen.getByRole("button", { name: "Скопировать инструкцию" }));
    await screen.findByText("Скопировано.");
    expect(writeText).toHaveBeenCalledWith(G + "tilda/");
  });

  it("ссылку отозвали, пока копировалась инструкция: она от ссылки не зависит, «скопировано»", async () => {
    let written: () => void = () => undefined;
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: () => new Promise<void>((ok) => { written = ok; }) } });
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: null });
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Скопировать инструкцию" }));
    fireEvent.click(screen.getByRole("button", { name: "Отозвать ссылку" }));
    fireEvent.click(screen.getByRole("button", { name: "Да, отозвать" }));
    await screen.findByText(/^Ссылка отозвана/);
    written();
    await screen.findByText("Скопировано.");
  });

  it("браузер не дал скопировать инструкцию: ее адрес виден, текст сообщения не раскрываем", async () => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) } });
    draw();
    await waitFor(() => expect(screen.getByRole("button", { name: "Запросить доступы" })).toHaveProperty("disabled", false));
    fireEvent.click(screen.getByRole("button", { name: "Запросить доступы" }));
    await screen.findByText(/^Ссылка готова/);
    fireEvent.click(screen.getByRole("button", { name: "Скопировать инструкцию" }));
    await screen.findByText(/^Копирование недоступно/);
    expect(screen.getByText(/^Копирование недоступно/).textContent).toContain(guideLink()!);
    expect(screen.queryByLabelText("Сообщение клиенту")).toBeNull();
  });

  it("повторное чтение настройки сорвалось: прочитанный тип сайта остается", async () => {
    mocks.api.getSiteSetup.mockResolvedValue(setupOf("tilda"));
    draw();
    await waitFor(() => expect(guideLink()).toBe(G + "tilda/"));
    mocks.api.getSiteSetup.mockRejectedValue(new Error("сеть"));
    setupChanged("setup");
    await screen.findByText(/^Не удалось узнать, запущена ли настройка/);
    expect(guideLink()).toBe(G + "tilda/");
  });

  const withBlog = { ...empty, blog: { status: "offer" as const, host: "blog.example.com", name: "blog.example.com" } };

  it("Тильда на своем домене: блог заводится той же кнопкой, имя видно до нажатия", async () => {
    mocks.api.getAccessLink.mockResolvedValue(withBlog);
    mocks.api.issueAccessLink.mockResolvedValue({ ...issued, blog: { ...withBlog.blog, status: "pending" } });
    draw();
    expect(await screen.findByRole("checkbox", { name: /Завести блог blog\.example\.com/ })).toHaveProperty("checked", true);
    await waitFor(() => expect(screen.getByRole("button", { name: "Запросить доступы" })).toHaveProperty("disabled", false));
    fireEvent.click(screen.getByRole("button", { name: "Запросить доступы" }));
    await screen.findByText(/^Блог blog\.example\.com: ждем, когда клиент добавит запись домена/);
    expect(mocks.api.issueAccessLink).toHaveBeenCalledWith("www.example.com", null, false, undefined, "blog.example.com");
    expect(mocks.refreshQuiet).toHaveBeenCalled();
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(document.body.textContent).not.toMatch(/завести не вышло/);
  });

  it.each([
    [true, /^Блог blog\.example\.com: домен подтвержден, но блог не откроется.*Что исправить, написано на странице по ссылке/],
    [false, /^Блог blog\.example\.com: домен подтвержден, но блог не откроется.*Создайте новую ссылку/],
  ])("запись домена с ошибкой: просим исправить, а не добавить; ссылка действует: %s", async (active, text) => {
    const blog = { ...withBlog.blog, status: "fix" as const };
    mocks.api.getAccessLink.mockResolvedValue(active ? { ...issued, url: null, blog } : { ...empty, ended: "expired", expires_at: "2026-01-01T00:00:00Z", blog });
    draw();
    await screen.findByText(text);
    expect(document.body.textContent).not.toMatch(/добавит запись домена/);
  });

  it("отметку сняли: только ссылка; сервер блог не завел: говорим об этом", async () => {
    mocks.api.getAccessLink.mockResolvedValue(withBlog);
    mocks.api.issueAccessLink.mockResolvedValue({ ...issued, blog: withBlog.blog });
    draw();
    const box = await screen.findByRole("checkbox");
    await waitFor(() => expect(screen.getByRole("button", { name: "Запросить доступы" })).toHaveProperty("disabled", false));
    fireEvent.click(box);
    fireEvent.click(screen.getByRole("button", { name: "Запросить доступы" }));
    await screen.findByText(/^Ссылка готова/);
    expect(mocks.api.issueAccessLink.mock.calls[0][4]).toBeUndefined();
    expect(document.body.textContent).not.toMatch(/завести не вышло/);
    fireEvent.click(screen.getByRole("button", { name: "Создать новую ссылку" }));
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "Да, создать" }));
    await screen.findByText(/Блог завести не вышло/);
    expect(mocks.api.issueAccessLink.mock.calls[1][4]).toBe("blog.example.com");
  });

  it("ссылка кончилась: причина названа, клиента не ждем, подключенное видно (№1206)", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...empty, ended: "expired", yandex: "connected", expires_at: "2026-01-01T00:00:00Z" });
    draw();
    await screen.findByText(/^Срок ссылки истек, клиент по ней ничего подключить не может/);
    screen.getByText("Яндекс: подключено");
    expect(document.body.textContent).not.toMatch(/ждем клиента|открыл страницу входа/);
    expect(endedText({ ...empty, ended: "revoked" })).toMatch(/^Ссылка отозвана/);
    expect(endedText({ ...empty, ended: null })).toBeNull();
    expect(endedText({ ...issued, ended: null })).toBeNull();
  });

  it("незаконченный вход и потерянный доступ: что попросить у клиента (№1206)", () => {
    const say = (yandex: "waiting" | "lost", reason: "expired" | "disconnected" | null, active = true) => stateText({ ...issued, active, yandex, reasons: { yandex: reason, google: null } }, "yandex");
    expect(say("waiting", null)).toBe("клиент открыл страницу входа");
    expect(say("waiting", "expired")).toMatch(/начал вход и не закончил.*ту же ссылку/);
    expect(say("lost", null)).toMatch(/по той же ссылке/);
    expect(say("lost", null, false)).toMatch(/отправьте новую ссылку/);
    expect(say("lost", "disconnected")).toMatch(/отключен в кабинете.*отправьте новую/);
  });

  it("сообщение называет отправителя: имя, а не логин или начало почты", () => {
    const user = mocks.me.user;
    expect(senderLine({ user, platform_role: "admin" })).toBe("Это Дарья из Echo AI.");
    for (const other of [{ display_name: "darya-k" }, { display_name: "Darya.K" }, { display_name: "Клиент" }, { display_name: "d.k", email: "d.k@example.com" }, { display_name: "d@example.com" }, { display_name: " " }])
      expect(senderLine({ user: { ...user, ...other }, platform_role: "super_admin" })).toBe("Пишет команда Echo AI.");
    expect(senderLine({ user, platform_role: "client" })).toBe("Это Дарья. Сайтом займется сервис Echo AI."); // клиент не сотрудник
    expect(senderLine({ user: { ...user, display_name: "darya-k" }, platform_role: "client" })).not.toMatch(/darya-k|команда/);
  });

  it("одна кнопка выдает ссылку, сообщение и QR; отзыв с подтверждением", async () => {
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    await screen.findByDisplayValue(issued.url);
    expect(mocks.api.issueAccessLink).toHaveBeenCalledWith("www.example.com", null, false, undefined);
    fireEvent.click(screen.getByText("Показать QR-код"));
    expect(screen.getByRole("img", { name: "QR-код приглашения" }).tagName.toLowerCase()).toBe("svg");
    fireEvent.click(screen.getByText("Текст сообщения"));
    const message = (screen.getByLabelText("Сообщение клиенту") as HTMLTextAreaElement).value;
    expect(message).toContain(issued.url);
    expect(message).toMatch(/^Здравствуйте! Это Дарья из Echo AI\. /);
    fireEvent.click(screen.getByText("Отозвать ссылку"));
    expect(mocks.api.revokeAccessLink).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Да, отозвать"));
    await waitFor(() => expect(mocks.api.revokeAccessLink).toHaveBeenCalledWith("www.example.com", "a"));
    await screen.findByRole("button", { name: "Запросить доступы" });
    expect(screen.queryByDisplayValue(issued.url)).toBeNull();
  });

  const offer = { version: "v1", actions: [
    { code: "webmaster_add", text: "Добавить сайт в Вебмастер.", separate: false },
    { code: "counter_new", text: "Счетчик поверх чужого.", separate: true }] };

  it("настройка не запущена: список действий у кнопки, согласие уходит вместе со ссылкой", async () => {
    mocks.api.getSiteSetup.mockResolvedValue({ status: "off", held: false, offer });
    draw();
    await screen.findByText("Добавить сайт в Вебмастер.");
    expect(screen.queryByText("Счетчик поверх чужого.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Запросить доступы" }));
    await screen.findByDisplayValue(issued.url);
    expect(mocks.api.issueAccessLink).toHaveBeenCalledWith("www.example.com", null, false, { version: "v1", actions: ["webmaster_add"] });
    fireEvent.click(screen.getByText("Создать новую ссылку"));
    expect(screen.queryByText("Добавить сайт в Вебмастер.")).toBeNull();
  });

  it("в блоге прежний номер: оба номера названы у списка согласия", async () => {
    mocks.api.getSiteSetup.mockResolvedValue({ status: "off", held: false, offer, values: { counter_id: "555002" }, blog_counter: "555001" });
    draw();
    await screen.findByText(/прежний счетчик № 555001, а для сайта выбран № 555002/);
  });

  it("новая ссылка при незапущенной настройке: список показан до подтверждения", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined });
    mocks.api.getSiteSetup.mockResolvedValue({ status: "off", held: false, yandex: true, offer });
    draw();
    const again = await screen.findByText("Создать новую ссылку");
    expect(screen.queryByText("Добавить сайт в Вебмастер.")).toBeNull();
    fireEvent.click(again);
    await screen.findByText("Добавить сайт в Вебмастер.");
    screen.getByText("Этой же кнопкой вы разрешаете нам:"); // Яндекс уже подключен: начнем сразу, клиента не ждем
    fireEvent.click(screen.getByText("Да, создать"));
    await waitFor(() => expect(mocks.api.issueAccessLink).toHaveBeenCalledWith("www.example.com", "a", false, { version: "v1", actions: ["webmaster_add"] }));
  });

  it("пока список не загружен, ссылку не выдаем; не загрузился: говорим, что будет только ссылка", async () => {
    let fail!: (e: Error) => void;
    mocks.api.getSiteSetup.mockReturnValue(new Promise((_, no) => { fail = no; }));
    draw();
    const button = await screen.findByRole("button", { name: "Запросить доступы" });
    expect(button).toHaveProperty("disabled", true);
    fail(new Error("сеть"));
    await screen.findByText(/Не удалось узнать, запущена ли настройка сайта/);
    fireEvent.click(button);
    await waitFor(() => expect(mocks.api.issueAccessLink).toHaveBeenCalledWith("www.example.com", null, false, undefined));
  });

  it("выдача и отзыв ссылки будят карточку настройки, ее запуск перечитывает согласие", async () => {
    const heard = vi.fn();
    const off = onSetupChanged("invite", heard);
    draw();
    await waitFor(() => expect(mocks.api.getSiteSetup).toHaveBeenCalledTimes(1));
    setupChanged("setup");
    await waitFor(() => expect(mocks.api.getSiteSetup).toHaveBeenCalledTimes(2));
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    await waitFor(() => expect(heard).toHaveBeenCalledTimes(1));
    fireEvent.click(await screen.findByText("Отозвать ссылку"));
    fireEvent.click(screen.getByText("Да, отозвать"));
    await waitFor(() => expect(heard).toHaveBeenCalledTimes(2));
    off();
  });

  it("настройка уже идет или клиент остановлен: согласие не просим и не отправляем", async () => {
    for (const s of [{ status: "active", held: false, offer }, { status: "off", held: true, offer }]) {
      mocks.api.getSiteSetup.mockResolvedValue(s);
      draw();
      fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
      await screen.findByDisplayValue(issued.url);
      expect(mocks.api.issueAccessLink).toHaveBeenLastCalledWith("www.example.com", null, false, undefined);
      cleanup();
    }
  });

  it("список действий изменился: показываем новый, ссылку не выдаем", async () => {
    mocks.api.getSiteSetup.mockResolvedValueOnce({ status: "off", held: false, offer });
    mocks.api.getSiteSetup.mockResolvedValue({ status: "off", held: false, channel: "tilda", offer: { version: "v2", actions: [{ code: "webmaster_add", text: "Новые слова.", separate: false }] } });
    mocks.api.issueAccessLink.mockRejectedValueOnce(new ApiRequestError("consent_outdated", 409));
    draw();
    await screen.findByText("Добавить сайт в Вебмастер.");
    fireEvent.click(screen.getByRole("button", { name: "Запросить доступы" }));
    await screen.findByText("Новые слова.");
    expect(document.querySelector<HTMLAnchorElement>("[data-connect-guide] a[target=_blank]")!.href).toMatch(/\/tilda\/$/); // тип сайта тоже свежий
    expect(screen.getByRole("alert").textContent).toContain("нажмите кнопку еще раз");
    fireEvent.click(screen.getByRole("button", { name: "Запросить доступы" }));
    await screen.findByDisplayValue(issued.url);
    expect(mocks.api.issueAccessLink).toHaveBeenLastCalledWith("www.example.com", null, false, { version: "v2", actions: ["webmaster_add"] });
  });

  it("строка WordPress: состояние словами, у другого движка строки нет", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, wordpress: "connected" });
    const { unmount } = draw();
    await screen.findByText("Сайт на WordPress: доступ для статей есть");
    unmount();
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, wordpress: null });
    draw();
    await screen.findByText(/^Яндекс:/);
    expect(screen.queryByText(/Сайт на WordPress:/)).toBeNull();
  });

  it("строка Telegram: состояние словами, без бота строки нет", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, telegram: "waiting" });
    draw();
    await screen.findByText("Telegram-канал: ждем код в канале или подтверждение");
    const changed = vi.fn();
    window.addEventListener("echo-telegram-changed", changed);
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, telegram: "connected", telegram_channel: "Кухни" });
    fireEvent(document, new Event("visibilitychange"));
    await screen.findByText("Telegram-канал: подключен, «Кухни». Проверьте, что это канал клиента");
    expect(changed).toHaveBeenCalledTimes(1);
    window.removeEventListener("echo-telegram-changed", changed);
    cleanup();
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, telegram: null });
    draw();
    await screen.findByText(/^Google:/);
    expect(screen.queryByText(/Telegram-канал:/)).toBeNull();
  });

  it("после перезагрузки ссылки нет: новая только с подтверждением, прежняя перестанет действовать", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined });
    draw();
    await screen.findByText(/Ссылку показываем один раз/);
    fireEvent.click(screen.getByText("Создать новую ссылку"));
    expect(mocks.api.issueAccessLink).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Да, создать"));
    await screen.findByDisplayValue(issued.url);
  });

  it("причина отказа и потеря доступа словами", () => {
    const failed = { ...issued, yandex: "failed" as const, reasons: { yandex: "other_account" as const, google: null } };
    expect(stateText(failed, "yandex")).toContain("Чтобы сменить аккаунт");
    expect(stateText({ ...issued, yandex: "missing" }, "yandex")).toBe("не подключено: в аккаунте клиента этого сайта нет");
    expect(stateText({ ...issued, yandex: "connected", reasons: { yandex: "unproven", google: null } }, "yandex")).toContain("убедитесь, что это аккаунт клиента");
    expect(stateText({ ...issued, google: "missing", reasons: { yandex: null, google: "saved" } }, "google")).toContain("отключите Google в «Настройках»");
    expect(stateText({ ...failed, yandex: "lost" }, "yandex")).toMatch(/^доступ перестал работать.*по той же ссылке/);
    expect(stateText({ ...issued, yandex: "unknown" as never }, "yandex")).toBe("нет данных");
  });

  it("Google подключен не полностью: какого права нет и что делать дальше", () => {
    const part = { ...issued, active: true, google: "connected" as const, google_gap: ["gsc" as const] };
    expect(stateText(part, "google")).toBe("подключено не полностью, нет доступа к Search Console. Клиент может добавить его по той же ссылке");
    expect(stateText({ ...part, active: false }, "google")).toContain("отправьте клиенту новую ссылку");
    expect(stateText({ ...part, google_gap: ["ga4"], google_gap_skipped: true }, "google")).toBe("подключено не полностью, нет доступа к GA4. Клиент это право пропустил, для работы оно не обязательно");
    expect(stateText({ ...part, google_gap_skipped: true }, "google")).toContain("без него не видно запросов из Google");
    expect(stateText({ ...part, reasons: { yandex: null, google: "other_account" } }, "google")).toContain("прежний доступ остался");
    expect(stateText({ ...part, reasons: { yandex: null, google: "unproven" } }, "google")).toContain("проверьте, что числа относятся к сайту клиента");
    expect(stateText({ ...part, google_gap: [] }, "google")).toBe("подключено");
  });

  it("сайта нет в Google клиента: шаг сотрудника виден и после закрытия ссылки, а до ответа клиента его нет", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...empty, google: "missing", google_missing: true });
    draw();
    expect((await screen.findByRole("link", { name: "Добавить сайт в Google" })).getAttribute("href")).toBe("/connect?step=google");
    expect(screen.getByText(/Google необязателен, остальное работает и без него/)).toBeTruthy();
    cleanup();
    mocks.api.getAccessLink.mockResolvedValue({ ...empty, google: "missing", google_missing: false });
    draw();
    await screen.findByRole("button", { name: "Запросить доступы" });
    expect(screen.queryByRole("link", { name: "Добавить сайт в Google" })).toBeNull();
  });

  it("Google подключен, а выбрать ресурс не удалось: сотрудник видит какой и куда идти", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...empty, google: "connected", google_notes: { gsc: "none", ga4: ["G-LIVE123456"] } });
    draw();
    expect((await screen.findByRole("link", { name: "Открыть выбор Google" })).getAttribute("href")).toBe("/connect?step=google");
    expect(screen.getByText(/на сайте работает код GA4 G-LIVE123456, а его ресурс не выбран/)).toBeTruthy();
    expect(screen.getByText(/сайт в Search Console не выбран/)).toBeTruthy();
    const said = (gsc: "part" | "other" | null, ga4: string[] = []) => googleNotes({ ...empty, google_notes: { gsc, ga4 } });
    expect(said("part")[0]).toContain("только раздел сайта");
    expect(said("other")[0]).toContain("другого адреса");
    expect(said(null, ["G-A", "G-B"])).toHaveLength(1);
    expect(said(null, ["G-A", "G-B"])[0]).toContain("G-A, G-B");
    expect([said(null), googleNotes(empty)]).toEqual([[], []]);
  });

  it("прежнего аккаунта больше нет: выбор снимается только после подтверждения", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, yandex: "missing", reasons: { yandex: "saved", google: null } });
    draw();
    await screen.findByText(/прав на сайт не видно/);
    fireEvent.click(screen.getByText("Прежнего аккаунта больше нет"));
    expect(screen.getByText(/Снимем прежний счетчик/)).toBeTruthy();
    expect(mocks.api.issueAccessLink).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Да, создать"));
    await screen.findByDisplayValue(issued.url);
    expect(mocks.api.issueAccessLink).toHaveBeenCalledWith("www.example.com", "a", true, undefined);
  });

  it.each([
    ["ссылки нет, ничего не подключено: строк нет", { wordpress: "missing", telegram: "missing" }, []],
    ["причина видна и без ссылки", { reasons: { yandex: "saved", google: "saved" } }, [/^Яндекс: не подключено: сайт был подключен/, /^Google: не подключено: сайт был подключен/]],
    ["потерянный доступ виден и без ссылки", { yandex: "lost", wordpress: "lost", telegram: "lost" }, [/^Яндекс: доступ перестал/, /^Сайт на WordPress: сайт перестал/, /^Telegram-канал: доступ к каналу потерян/]],
    ["соцсети: клиент еще не ответил", { active: true, expires_at: issued.expires_at, yandex: "connected", google: "connected", wordpress: null, telegram: "pending", social: { chosen: null, vk: "none", vk_group: null, dzen: null } },
      [/^Яндекс/, /^Google/, /^Соцсети: клиент еще не ответил/, /^Telegram-канал: ждем/]],
    ["соцсети: ждем только то, что клиент отметил", { active: true, expires_at: issued.expires_at, yandex: "connected", google: "connected", wordpress: null, telegram: "pending", social: { chosen: ["vk"], vk: "none", vk_group: null, dzen: null } },
      [/^Яндекс/, /^Google/, /^Соцсети клиента: ВКонтакте$/, /^Сообщество ВКонтакте: ждем клиента$/]],
    ["соцсети: подключенное названо", { yandex: "connected", google: "connected", wordpress: null, telegram: "connected", telegram_channel: "Кухни", social: { chosen: ["tg", "vk", "dzen"], vk: "connected", vk_group: "Окна", dzen: "https://dzen.ru/kuhni" } },
      [/^Яндекс/, /^Google/, /^Соцсети клиента: Telegram, ВКонтакте, Дзен$/, /«Окна». Проверьте, что это сообщество клиента$/, /^Дзен: адрес указан, dzen.ru\/kuhni$/, /«Кухни»/]],
    ["соцсетей нет", { yandex: "connected", google: "connected", wordpress: null, telegram: "pending", active: true, expires_at: issued.expires_at, social: { chosen: [], vk: "none", vk_group: null, dzen: null } },
      [/^Яндекс/, /^Google/, /^Соцсети: клиент ответил, что их нет$/]],
    ["ссылка действует: видно, чего нет", { active: true, expires_at: issued.expires_at, yandex: "missing", google: "pending", wordpress: "missing", telegram: "missing" },
      [/^Яндекс: не подключено: в аккаунте/, /^Google: ждем/, /^Сайт на WordPress: доступа нет/, /^Telegram-канал: не подключен/]],
  ])("строки сервисов: %s", async (_name, over, expected) => {
    mocks.api.getAccessLink.mockResolvedValue({ ...empty, ...over });
    draw();
    await screen.findByRole("button", { name: /Запросить доступы|Создать новую ссылку/ });
    const rows = screen.queryAllByRole("listitem").map((x) => x.textContent ?? "");
    expect(rows).toHaveLength(expected.length);
    expected.forEach((want, i) => expect(rows[i]).toMatch(want));
  });

  const hub = { status: "pending" as const, reason: null, main: true, repo: null, next: null };
  it.each([
    [{ status: "pending" }, /ждем клиента/], [{ status: "pending", main: false }, /спросим клиента, лежит ли сайт на GitHub/],
    [{ status: "waiting" }, /ушел на GitHub и еще не вернулся/], [{ status: "waiting", reason: "expired" }, /не закончил.*ту же ссылку/],
    [{ status: "choosing" }, /выбирает репозиторий/], [{ status: "requested" }, /владелец организации одобрит.*«Владелец одобрил, продолжить»/],
    [{ status: "skipped" }, /статьям пока некуда выходить/], [{ status: "skipped", main: false }, /не обязательно/],
    [{ status: "failed", reason: "not_this_site" }, /не указан адрес этого сайта.*Website/], [{ status: "failed", reason: "xyz" }, /GitHub отказал или не ответил/],
    [{ status: "failed", reason: "constructor" }, /GitHub отказал или не ответил/],
    [{ status: "lost", reason: "app_removed" }, /перестал работать.*ту же ссылку/], [{ status: "off" }, /отключен в кабинете.*отправьте новую/],
    [{ status: "novoe" }, /нет данных/],
  ])("GitHub: состояние шага словами, %o", async (over, want) => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, github: { ...hub, ...over } });
    draw();
    expect((await screen.findByText(/^Сайт на GitHub: /)).textContent).toMatch(want);
    expect(screen.queryByText(/он подключит/)).toBeNull(); // ссылка отправлена: объяснять ее больше не надо (замечание 19)
    expect(document.querySelector("[data-github-next]")).toBeNull();
  });

  it("GitHub по ссылке: пока ссылки нет, среди обещанного назван сайт", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, active: false, url: undefined, github: hub });
    draw();
    expect((await screen.findByText(/он подключит .*сайт/)).textContent).toContain("Регистрация и пароли не нужны");
  });

  it.each([
    ["study", ["clients"], /кабинет изучит репозиторий/, "/connect?step=access"], ["confirm", ["clients"], /Предложение готово/, "/connect?step=access"],
    ["article", ["clients"], /Нужна одна в разделе для статей.*«Изучить репозиторий заново»/, "/connect?step=access"],
    ["team", ["clients"], /ждет подтверждения команды Echo AI.*«Клиентах», «Что стоит»/, "/admin/clients/p1"],
    ["team", [], /формат статей проверяет команда Echo AI/, "/connect?step=access"],
  ])("GitHub подключен, дальше %s: шаг и ссылка, без «ничего не нужно»", async (next, sections, want, to) => {
    mocks.me.admin_sections = sections;
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, github: { ...hub, status: "connected", repo: "acme/site", next } });
    draw();
    expect((await screen.findByText(/^Сайт на GitHub: /)).textContent).toMatch(/подключен репозиторий acme\/site\. Проверьте/);
    const line = document.querySelector("[data-github-next]")!;
    expect(line.textContent).toMatch(want);
    expect(line.textContent).not.toMatch(/ничего не нужно/);
    expect(line.querySelector("a")?.getAttribute("href")).toBe(to);
    mocks.me.admin_sections = ["clients"];
  });

  it("GitHub: без ссылки и для другого движка строки нет, потерянный доступ виден", async () => {
    for (const [github, active, shown] of [[null, true, 0], [{ ...hub, status: "missing" }, false, 0], [{ ...hub, status: "lost" }, false, 1]] as const) {
      mocks.api.getAccessLink.mockResolvedValue({ ...empty, active, github });
      draw();
      await screen.findByRole("button", { name: /Запросить доступы|Создать новую ссылку/ });
      expect(screen.queryAllByText(/^Сайт на GitHub: /)).toHaveLength(shown);
      if (shown) screen.getByText(/Отправьте новую ссылку/);
      cleanup();
    }
  });

  it("клиент подключил сервис: остальные строки экрана перечитываются", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    draw();
    await screen.findByRole("button", { name: "Запросить доступы" });
    expect(screen.queryByText(/не подключено/)).toBeNull(); // об этом уже говорит список подключений выше
    expect(mocks.refreshQuiet).not.toHaveBeenCalled();
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, yandex: "connected" });
    await vi.advanceTimersByTimeAsync(15000);
    await screen.findByText("Яндекс: подключено");
    expect(mocks.refreshQuiet).toHaveBeenCalledTimes(1);
  });

  it("/api/me не ответил: повторяем при следующем опросе, после удачи не спрашиваем", async () => {
    mocks.refreshQuiet.mockResolvedValueOnce(false);
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, yandex: "connected" });
    draw();
    for (const [polls, asked] of [[1, 1], [2, 2], [3, 2]]) {
      if (polls > 1) fireEvent(document, new Event("visibilitychange"));
      await waitFor(() => expect(mocks.api.getAccessLink).toHaveBeenCalledTimes(polls));
      await new Promise((done) => setTimeout(done, 0));
      expect(mocks.refreshQuiet).toHaveBeenCalledTimes(asked);
    }
  });

  it("код сервера показывается словами", async () => {
    mocks.api.issueAccessLink.mockRejectedValue(new ApiRequestError("too_many_requests", 429, { retry_after: 60 }));
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    expect((await screen.findByRole("alert")).textContent).toContain("слишком много запросов");
  });

  it("переход «Запросить доступ» с других экранов ставит фокус на карточку", async () => {
    draw("/connect#access-invite");
    await screen.findByRole("button", { name: "Запросить доступы" });
    expect(document.activeElement?.id).toBe("access-invite");
  });

  it("подводит к карточке после того, как оболочка вернула страницу в начало", async () => {
    const calls: string[] = [];
    Element.prototype.scrollIntoView = function (this: Element) { calls.push(this.id); };
    try {
      draw("/connect#access-invite");
      expect(calls).toEqual([]); // сразу при показе бесполезно: оболочка прокрутит в начало следом
      await waitFor(() => expect(calls).toContain("access-invite"));
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  it("участнику и поддержке карточка не показывается", () => {
    mocks.me.membership_role = "member";
    const view = draw();
    expect(view.container.textContent).toBe("");
    view.unmount();
    mocks.me.membership_role = "owner";
    mocks.me.support = {};
    expect(draw().container.textContent).toBe("");
    expect(mocks.api.getAccessLink).not.toHaveBeenCalled();
  });

  it("ответ после смены проекта отбрасывается", async () => {
    let finish: (value: typeof issued) => void = () => {};
    mocks.api.issueAccessLink.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    setActiveProject("p2");
    finish(issued);
    await waitFor(() => expect(mocks.api.issueAccessLink).toHaveBeenCalled());
    expect(screen.queryByDisplayValue(issued.url)).toBeNull();
  });

  const poll = () => fireEvent(document, new Event("visibilitychange"));

  it("ссылку заменили в другом окне: начатое подтверждение и слова о прежней снимаются (№1206)", async () => {
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    await screen.findByText(/^Ссылка готова/);
    fireEvent.click(screen.getByText("Отозвать ссылку"));
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, id: "b", url: undefined }); // срок тот же, ссылка другая
    poll();
    await screen.findByText(/^Действует новая ссылка/);
    for (const gone of ["Да, отозвать", /^Ссылка готова/]) expect(screen.queryByText(gone)).toBeNull();
    expect(screen.queryByDisplayValue(issued.url)).toBeNull();
    fireEvent.click(screen.getByText("Отозвать ссылку"));
    fireEvent.click(screen.getByText("Да, отозвать"));
    await waitFor(() => expect(mocks.api.revokeAccessLink).toHaveBeenCalledWith("www.example.com", "b"));
  });

  it("ссылку сменили, пока браузер копировал: говорим, что скопирована прежняя (раунд 9 №1206)", async () => {
    const done: { ok: () => void; no: (e: Error) => void }[] = [];
    Object.defineProperty(navigator, "clipboard", { value: { writeText: () => new Promise<void>((ok, no) => done.push({ ok, no })) }, configurable: true });
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    const press = async () => fireEvent.click(await screen.findByRole("button", { name: "Скопировать сообщение" }));
    await press();
    done.pop()!.ok();
    await screen.findByText("Скопировано."); // ссылка та же
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined });
    poll(); // опрос без перемен ссылку не меняет
    await press();
    // новую выпустили в этом же окне
    mocks.api.issueAccessLink.mockResolvedValue({ ...issued, id: "b", url: issued.url + "2" });
    fireEvent.click(screen.getByText("Создать новую ссылку"));
    fireEvent.click(screen.getByText("Да, создать"));
    await screen.findByDisplayValue(issued.url + "2");
    done.pop()!.ok();
    await screen.findByText(/^Скопирована прежняя ссылка.*Скопируйте новую в этой карточке/);
    // заменили в другом окне
    await press();
    await press();
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, id: "c", url: undefined });
    poll();
    await screen.findByText(/^Действует новая ссылка/);
    done.pop()!.no(new Error("запрет")); // ничего не скопировалось: предупреждение остается
    await new Promise((resolve) => setTimeout(resolve));
    expect(screen.queryByText(/^Копирование недоступно/)).toBeNull();
    done.pop()!.ok();
    await screen.findByText(/^Скопирована прежняя ссылка, она уже не действует\. Не отправляйте.*Действует новая ссылка/);
  });

  it("ссылку отозвали, пока браузер копировал: просим новую, а не «Скопировано» (раунд 9 №1206)", async () => {
    let ok: () => void = () => {};
    Object.defineProperty(navigator, "clipboard", { value: { writeText: () => new Promise<void>((resolve) => { ok = resolve; }) }, configurable: true });
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    fireEvent.click(await screen.findByRole("button", { name: "Скопировать ссылку" }));
    mocks.api.getAccessLink.mockResolvedValue({ ...empty, ended: "revoked" });
    poll();
    await waitFor(() => expect(screen.queryByDisplayValue(issued.url)).toBeNull());
    ok();
    await screen.findByText(/^Скопирована прежняя ссылка.*Запросите доступы новой ссылкой/);
  });

  it("выкат: номер появился у той же ссылки, адрес на экране остается", async () => {
    mocks.api.issueAccessLink.mockResolvedValue({ ...issued, id: undefined });
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    await screen.findByDisplayValue(issued.url);
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, yandex: "connected" });
    poll();
    await screen.findByText("Яндекс: подключено");
    screen.getByDisplayValue(issued.url);
    expect(screen.queryByText(/^Действует новая/)).toBeNull();
  });

  it("сервер узнал о новой ссылке раньше экрана: отзыва нет, карточка перечитана", async () => {
    mocks.api.getAccessLink.mockResolvedValueOnce({ ...issued, url: undefined });
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, id: "b", url: undefined });
    mocks.api.revokeAccessLink.mockRejectedValue(new ApiRequestError("link_changed", 409));
    draw();
    fireEvent.click(await screen.findByText("Отозвать ссылку"));
    fireEvent.click(screen.getByText("Да, отозвать"));
    await screen.findByText(/^Действует новая ссылка/);
    expect(screen.queryByText("Да, отозвать")).toBeNull();
    expect(mocks.api.revokeAccessLink).toHaveBeenCalledTimes(1);
  });

  it("отзыв не ждет загрузки настроек сайта", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined });
    mocks.api.getSiteSetup.mockReturnValue(new Promise(() => undefined));
    draw();
    fireEvent.click(await screen.findByText("Создать новую ссылку"));
    expect(screen.getByText("Да, создать")).toHaveProperty("disabled", true); // список действий еще не показан
    fireEvent.click(screen.getByText("Отмена"));
    fireEvent.click(screen.getByText("Отозвать ссылку"));
    fireEvent.click(screen.getByText("Да, отозвать"));
    await waitFor(() => expect(mocks.api.revokeAccessLink).toHaveBeenCalledTimes(1));
  });

  it("ссылка не создалась: удачный опрос этого не стирает, новое нажатие стирает", async () => {
    mocks.api.issueAccessLink.mockRejectedValueOnce(new Error("сеть"));
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    await waitFor(() => expect(mocks.api.getAccessLink).toHaveBeenCalledTimes(2)); // сверили, что вышло
    poll();
    await waitFor(() => expect(mocks.api.getAccessLink).toHaveBeenCalledTimes(3));
    await screen.findByText(/^Не удалось создать ссылку/);
    fireEvent.click(screen.getByRole("button", { name: "Запросить доступы" }));
    await screen.findByDisplayValue(issued.url);
    expect(screen.queryByText(/^Не удалось создать ссылку/)).toBeNull();
  });

  it("ответ на выпуск потерялся, а ссылка создана: говорим об этом, сами не перевыпускаем", async () => {
    mocks.api.getAccessLink.mockResolvedValueOnce(empty);
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined });
    mocks.api.issueAccessLink.mockRejectedValue(new Error("сеть"));
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    await screen.findByText(/^Действует новая ссылка, ее адреса в этом окне нет/);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(mocks.api.issueAccessLink).toHaveBeenCalledTimes(1);
  });

  it("сбой чтения снимается следующим удачным чтением, адрес ссылки остается", async () => {
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    await screen.findByDisplayValue(issued.url);
    mocks.api.getAccessLink.mockRejectedValueOnce(new Error("сеть"));
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined });
    poll();
    await screen.findByRole("alert");
    poll();
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    screen.getByDisplayValue(issued.url);
  });

  it("владельцу-клиенту: неизвестно, есть ли ссылка, это не «ссылок нет»", async () => {
    const view = () => render(<MemoryRouter><AccessInvite onlyActive /></MemoryRouter>);
    mocks.api.getAccessLink.mockRejectedValueOnce(new Error("сеть"));
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined });
    view();
    expect((await screen.findByRole("alert")).textContent).toMatch(/^Не удалось проверить, действует ли ссылка/);
    expect(screen.queryByText(/Запросить доступы|Создать новую/)).toBeNull();
    fireEvent.click(screen.getByText("Проверить еще раз"));
    await screen.findByText("Отозвать ссылку");
    cleanup();
    mocks.api.getAccessLink.mockResolvedValueOnce(empty);
    mocks.api.getAccessLink.mockRejectedValue(new Error("сеть"));
    const quiet = view();
    await waitFor(() => expect(mocks.api.getAccessLink).toHaveBeenCalledTimes(3));
    poll();
    await waitFor(() => expect(mocks.api.getAccessLink).toHaveBeenCalledTimes(4));
    await new Promise((done) => setTimeout(done, 0));
    expect(quiet.container.textContent).toBe(""); // уже знаем, что ссылки нет
  });

  it("Google на сервере выключен: клиента по нему не ждем и не обещаем", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, yandex: "connected", google: "pending", google_missing: true, google_available: false });
    draw();
    await screen.findByText("Яндекс: подключено");
    expect(document.body.textContent).not.toMatch(/Google/);
    expect(document.body.textContent).not.toContain("Регистрация"); // ссылка уже есть: что она дает, второй раз не объясняем
    cleanup();
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, google: "connected", google_available: false });
    draw();
    await screen.findByText("Google: подключено"); // работающий доступ виден
    cleanup();
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, active: false, url: undefined, yandex: "missing", google: "missing", google_available: false });
    draw();
    await waitFor(() => expect(document.body.textContent).toContain("он подключит Яндекс. Регистрация"));
  });

  it("WordPress потерял доступ: пока ссылка действует, зовем по ней же", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, wordpress: "lost" });
    draw();
    const row = await screen.findByText(/^Сайт на WordPress:/);
    expect(row.textContent).toMatch(/ту же ссылку и нажать «Подключить сайт повторно»/);
    expect(row.textContent).not.toMatch(/новую/);
  });

  it("кириллический домен: в карточке и сообщении буквами, на сервер уходит прежняя запись", async () => {
    const url = mocks.me.site.url, domain = "xn--80atjc.xn--p1ai";
    mocks.me.site.url = "https://окна.рф/";
    try {
      mocks.api.getAccessLink.mockResolvedValue({ ...empty, domain });
      mocks.api.issueAccessLink.mockResolvedValue({ ...issued, domain });
      draw();
      fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
      await screen.findByDisplayValue(issued.url);
      expect(mocks.api.issueAccessLink).toHaveBeenCalledWith(domain, null, false, undefined);
      fireEvent.click(screen.getByText("Текст сообщения"));
      expect((screen.getByLabelText("Сообщение клиенту") as HTMLTextAreaElement).value).toContain("с сайтом окна.рф,");
      expect(document.body.textContent).not.toContain("xn--");
    } finally {
      mocks.me.site.url = url;
    }
  });

  it.each(["Скопировать ссылку", "Скопировать сообщение"])("«%s» у двух сайтов, первая копия записалась последней: «Скопировано» снимаем (№1206)", async (name) => {
    const done: (() => void)[] = [];
    Object.defineProperty(navigator, "clipboard", { value: { writeText: () => new Promise<void>((ok) => done.push(ok)) }, configurable: true });
    const view = draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    fireEvent.click(await screen.findByRole("button", { name }));
    mocks.me.client.id = "p2";
    setActiveProject("p2");
    mocks.api.issueAccessLink.mockResolvedValue({ ...issued, id: "b", url: issued.url + "2" });
    view.rerender(<MemoryRouter initialEntries={["/connect"]}><AccessInvite /></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    await screen.findByDisplayValue(issued.url + "2");
    fireEvent.click(screen.getByRole("button", { name }));
    done[1]();
    await screen.findByText("Скопировано.");
    done[0]();
    await screen.findByText(/прежняя копия, в том числе ссылка другого сайта/);
    expect(screen.queryByText("Скопировано.")).toBeNull();
  });
});

describe("блог вместе со ссылкой у только что добавленного сайта (№1206)", () => {
  const offer = { status: "offer" as const, host: "blog.www.example.com", name: "blog.www.example.com" };
  beforeEach(() => Object.assign(mocks.api, { getProbe: vi.fn().mockResolvedValue(null), probeSite: vi.fn().mockResolvedValue({}), addAccessBlog: vi.fn().mockResolvedValue({}) }));
  afterEach(() => { for (const k of ["getProbe", "probeSite", "addAccessBlog"]) delete (mocks.api as Record<string, unknown>)[k]; });
  const probes = () => (mocks.api as unknown as { probeSite: ReturnType<typeof vi.fn>; getProbe: ReturnType<typeof vi.fn>; addAccessBlog: ReturnType<typeof vi.fn> });

  it("сайт еще не смотрели: смотрим сами и показываем отметку", async () => {
    mocks.api.getAccessLink.mockResolvedValueOnce(empty).mockResolvedValue({ ...empty, blog: offer });
    draw();
    expect(await screen.findByRole("checkbox", { name: /Завести блог/ })).toBeTruthy();
    expect(probes().probeSite).toHaveBeenCalledTimes(1);
  });

  it("проба этого сайта уже есть: второй раз не смотрим", async () => {
    probes().getProbe.mockResolvedValue({ url: "https://www.example.com", status: "ok" });
    draw();
    await waitFor(() => expect(probes().getProbe).toHaveBeenCalled());
    await screen.findByRole("button", { name: /Запросить доступы/ });
    expect(probes().probeSite).not.toHaveBeenCalled();
  });

  it("прошлая проверка не удалась: недавнюю не повторяем, старую повторяем", async () => {
    const failed = (ago: number) => ({ url: "https://www.example.com", status: "no_data", checked_at: new Date(Date.now() - ago).toISOString() });
    probes().getProbe.mockResolvedValue(failed(60_000));
    draw();
    await screen.findByRole("button", { name: /Запросить доступы/ });
    expect(probes().probeSite).not.toHaveBeenCalled();
    cleanup();
    probes().getProbe.mockResolvedValue(failed(3_600_000));
    probes().probeSite.mockRejectedValue(new Error("limit"));
    draw();
    await waitFor(() => expect(probes().probeSite).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByText(/Проверяем сайт/)).toBeNull()); // отказ выдаче ссылки не мешает
    expect(screen.getByRole("button", { name: /Запросить доступы/ })).toBeTruthy();
  });

  it("предложение устарело: блог не заведен, карточка перечитана", async () => {
    probes().getProbe.mockResolvedValue({ url: "https://www.example.com", status: "ok" });
    probes().addAccessBlog.mockRejectedValue(new ApiRequestError("blog_offer_changed", 409));
    mocks.api.getAccessLink.mockResolvedValueOnce({ ...issued, blog: offer }).mockResolvedValue(issued);
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Завести блог" }));
    await screen.findByText(/настройки блога изменились, поэтому блог не заведен/);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Завести блог" })).toBeNull());
  });

  it("ссылка уже выдана: блог добавляется к ней, новая ссылка не нужна", async () => {
    probes().getProbe.mockResolvedValue({ url: "https://www.example.com", status: "ok" });
    mocks.api.getAccessLink.mockResolvedValueOnce({ ...issued, blog: offer }).mockResolvedValue({ ...issued, blog: { ...offer, status: "pending" } });
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Завести блог" }));
    await screen.findByText(/Блог заведен/);
    expect(probes().addAccessBlog).toHaveBeenCalledWith("www.example.com", offer.host);
    expect(mocks.api.issueAccessLink).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Завести блог" })).toBeNull());
  });
});
