import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, BlogPlace, Engine, Me, PublishConnection, SiteProbe } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { BlogConnect } from "./BlogConnect";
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
async function show(me: Me, path: string, over: Record<string, unknown> = {}) {
  const api = {
    me: vi.fn(async () => me),
    getProbe: vi.fn().mockResolvedValue(null),
    getPublishConnection: vi.fn().mockResolvedValue(pc()),
    setPublishHandoff: vi.fn(async (mode: string | null) => pc({ state: mode === "agent" || mode === "developer" ? "developer_pending" : "action_required", handoff: mode as PublishConnection["handoff"], handoff_at: "2026-12-18T06:00:00Z" })),
    checkPublishConnection: vi.fn().mockResolvedValue({ ...pc({ state: "connected", kind: "repo", reason: null, fix: null }), check: { ran: true, kind: "repo", error: null, problem: null } }),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
    getRepoAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, consent_version: "v" }),
    getBlog: vi.fn().mockResolvedValue(blogView()),
    saveBlogPlace: vi.fn(),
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

  it("сайт как у Лиды (Astro, раздел /blog/ найден): адрес, «Мы нашли блог», четыре действия, без технических слов", async () => {
    await show(meWith("unknown", null), "/connect?step=access", { getProbe: vi.fn().mockResolvedValue(astroProbe) });
    await screen.findByRole("heading", { name: "Подключение блога" });
    expect(await screen.findByText("https://ventprom.example/blog/")).toBeTruthy();
    await screen.findByText(/Мы нашли блог на вашем сайте/);
    for (const name of ["Подключить автоматически", "Передать задачу ИИ-агенту", "Инструкция для разработчика", "Подключить позже", "Проверить подключение"])
      expect(screen.getByRole("button", { name })).toBeTruthy();
    const text = visibleText();
    for (const word of ["GitHub", "токен", "pull request", "запрос на слияние", "Astro", "движок", "запис"]) expect(text).not.toContain(word);
    // успеха нет: сохранен только найденный адрес
    expect(text).not.toContain("Подключено");
    expect(screen.getByText("Требуется ваше действие")).toBeTruthy();
  });

  it("«Подключить автоматически» у сайта как у Лиды сам сохраняет движок и раздел, затем открывает установку приложения", async () => {
    const api = await show(meWith("unknown", null), "/connect?step=access", { getProbe: vi.fn().mockResolvedValue(astroProbe) });
    await userEvent.click(await screen.findByRole("button", { name: "Подключить автоматически" }));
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
    expect(await screen.findByText("Ожидается подключение ИИ-агентом")).toBeTruthy();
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
    expect(await screen.findByText("Ожидается подключение разработчиком")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Скопировать ссылку" }));
    expect(String(write.mock.calls[1][0])).toContain("/handoff#");
  });

  it("«Подключить позже» в помощнике отмечает отложенное и ведет на следующий шаг", async () => {
    const api = await show(meWith("unknown", null), "/connect?step=access&guided=1", { getProbe: vi.fn().mockResolvedValue(astroProbe) });
    await userEvent.click(await screen.findByRole("button", { name: "Подключить позже" }));
    await waitFor(() => expect(api.setPublishHandoff).toHaveBeenCalledWith("later"));
    await waitFor(() => expect(screen.getByTestId("where").textContent).toContain("step=done"));
  });

  it("«Проверить подключение» спрашивает сервер и показывает свежий статус", async () => {
    const api = await show(meWith("static", "path", "https://ventprom.example/blog/"), "/connect?step=access");
    await userEvent.click(await screen.findByRole("button", { name: "Проверить подключение" }));
    await waitFor(() => expect(api.checkPublishConnection).toHaveBeenCalled());
    expect(await screen.findByText("Подключено, автоматическая публикация доступна")).toBeTruthy();
    expect(screen.getByText("Проверили только что: все работает.")).toBeTruthy();
    // подключено: четыре действия больше не нужны
    expect(screen.queryByRole("button", { name: "Подключить автоматически" })).toBeNull();
  });

  it("сохранен только адрес раздела (Тильда без подключения): «Ручная публикация», а не «Подключено»", async () => {
    await show(meWith("tilda", "path", "https://ventprom.example/blog/"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "manual", reason: "manual_section", fix: null, blog_place: "path", blog_url: "https://ventprom.example/blog/" })),
    });
    expect(await screen.findByText("Ручная публикация")).toBeTruthy();
    expect(visibleText()).not.toContain("Подключено");
  });

  it.each([
    ["error", { state: "error", kind: "repo", reason: "needs_attention", fix: "app_removed" }, "Ошибка подключения", /установите его заново/i],
    ["team_pending", { state: "team_pending", kind: "repo", reason: "format_pending", fix: null }, "Доступ есть, остальное настраиваем мы", /От вас ничего не нужно/],
    ["dns_pending", { state: "action_required", kind: "blog", reason: "no_access", fix: "dns_pending" }, "Требуется ваше действие", /Добавьте запись домена/],
  ] as const)("статус %s: однозначный заголовок и что сделать", async (_n, over, title, text) => {
    await show(meWith("static", "path", "https://ventprom.example/blog/"), "/connect?step=access", { getPublishConnection: vi.fn().mockResolvedValue(pc(over as Partial<PublishConnection>)) });
    expect(await screen.findByText(title)).toBeTruthy();
    expect(screen.getByText(text)).toBeTruthy();
  });

  it("WordPress: «Подключить автоматически» открывает разрешение доступа WordPress", async () => {
    await show(meWith("wordpress", null), "/connect?step=access");
    await userEvent.click(await screen.findByRole("button", { name: "Подключить автоматически" }));
    expect(await screen.findByRole("heading", { name: /Доступ к сайту на WordPress/ })).toBeTruthy();
  });

  it("блог на поддомене: «Подключить автоматически» открывает карточку блога с записью домена", async () => {
    await show(meWith("tilda", "subdomain"), "/connect?step=access");
    await userEvent.click(await screen.findByRole("button", { name: "Подключить автоматически" }));
    expect(await screen.findByRole("heading", { name: "Блог на вашем поддомене" })).toBeTruthy();
  });

  it("раздел сайта на Битриксе: сами не ставим, первым идет «Передать задачу ИИ-агенту»", async () => {
    await show(meWith("bitrix", "path", "https://ventprom.example/blog/"), "/connect?step=access", {
      getPublishConnection: vi.fn().mockResolvedValue(pc({ state: "manual", reason: "manual_section", fix: null })),
    });
    await screen.findByText("Ручная публикация");
    expect(screen.queryByRole("button", { name: "Подключить автоматически" })).toBeNull();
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
    expect(await screen.findByText("Ручная публикация")).toBeTruthy();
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
