import { render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, ArticleSummary, Connection, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import Connect from "./Connect";
import Home from "./Home";
import { homeStubs, pcStub } from "./homeStubs";

// Issue #568, повторный E2E 16.12 (#558): у Лиды на WordPress подключены Метрика, Вебмастер, Search Console и GA4, пароль приложения
// не выдан, статья утверждена. «Подключения» говорили «5 из 6, доступ не подключен», статья «Ждет доступа к сайту», а «Обзор»
// писал «Нет данных по шагам: 1» и «Подключено 4 из 4». Теперь «Обзор» знает то же, что два других экрана.

const ya: Connection = { provider: "yandex", status: "connected", scopes: [], updated_at: null };
const google: Connection = { provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: null };
const lida: Me = {
  user: { id: "u", display_name: "Лида Иванова", yandex_login: "lida", email: null, yandex_linked: true },
  client: { id: "c1", name: "Лида", slug: "lida" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [ya, google],
  google_available: true,
  site: { url: "https://lida.example", engine: "wordpress", metrika_counter_id: "1", webmaster_host_id: "https:lida.example:443", gsc_site_url: "sc-domain:lida.example", ga4_property_id: "7" },
};
const approvedNoAccess: ArticleSummary = { id: "a1", slug: "a1", title: "Статья", status: "approved", publish_at: null, updated_at: "2026-12-16T00:00:00Z", publish_target: { ready: false, kind: "wordpress", reason: "no_access" } };

function api(over: Record<string, unknown> = {}) {
  return {
    ...homeStubs(),
    me: vi.fn().mockResolvedValue(lida),
    getDzenAccess: vi.fn().mockResolvedValue({ url: null, telegram: null }),
    getPublishing: vi.fn().mockResolvedValue({ site: null, paused: null, limits: { site_per_day: 1, channel_per_day: 1 }, channels: [] }),
    getThreadsAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, profile: null, profile_url: null, checked_at: null, autopost: false, available: false, ready: false, consent_version: "", problem: null }),
    getVkAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, group: null, group_url: null, checked_at: null, autopost: false, available: true, consent_version: "", problem: null }),
    siteReport: vi.fn().mockResolvedValue({ week_start: null, week_end: null, lines: [], waiting: "no_sources", bot: true, chats: [] }), getTelegramAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, bot: "echo_ai_bot", add_url: null, channel: null, channel_title: null, checked_at: null, pending: null, consent_version: "", problem: null }),
    getBrief: vi.fn().mockResolvedValue({ data: { company: "К", services: "У", regions: "Р" }, updated_at: null }),
    listArticles: vi.fn().mockResolvedValue([approvedNoAccess]),
    getSitePlan: vi.fn().mockResolvedValue({ site: null, running: false, started_at: null, finished_at: null, plan: null, outdated: false, retry_after: 0, waiting: false }),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
    getBlog: vi.fn().mockResolvedValue({ configured: false, state: "not_configured", host: null }),
    getProbe: vi.fn().mockResolvedValue(null),
    getPublishConnection: vi.fn().mockResolvedValue(pcStub("action_required", "wordpress", { reason: "no_access", fix: "no_access" })),
    ...over,
  };
}
function Ready({ what }: { what: "home" | "connect" }) {
  const { state } = useSession();
  if (state.status !== "ready") return null;
  return what === "home" ? <Home /> : <Connect />;
}
function show(a: ReturnType<typeof api>, what: "home" | "connect", path = "/") {
  return render(
    <ApiProvider api={a as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Ready what={what} />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}
const launch = () => within(screen.getByRole("heading", { name: "Запуск" }).closest("section")!);

describe("«Обзор» и публикация (Issue #568)", () => {
  beforeEach(() => window.localStorage.clear());

  it("доступ WordPress не выдан, статья утверждена: шапка и «Нужно от вас» говорят, что статья не выйдет, а не «все в порядке»", async () => {
    show(api(), "home");
    await screen.findByText("Готовые статьи не выходят: 1. Для публикации статей осталось: 1 (Подключение блога).");
    const need = screen.getByRole("heading", { name: "Нужно от вас" }).closest("section")!;
    expect(within(need).getByText("1 готовая статья не выйдет")).toBeTruthy();
    expect(within(need).getByRole("link", { name: "Подключить блог" }).getAttribute("href")).toBe("/connect?step=access");
    // Одно действие: в блоке ровно одна кнопка.
    expect(within(need).getAllByRole("link")).toHaveLength(1);
    const access = document.querySelector('[data-step="access"]') as HTMLElement;
    expect(within(access).getByText("Не подключено")).toBeTruthy();
    expect(within(access).getByText(/без него статьи на сайт не выйдут/)).toBeTruthy();
    expect(screen.queryByText(/Все обязательные шаги запуска пройдены/)).toBeNull();
    expect(screen.queryByText(/Нет данных/)).toBeNull();
    // «не выйдет» сказано один раз, в «Нужно от вас» (аудит #865: прежде повторялось в блоке пакета)
    expect(screen.getAllByText(/не выйд/).length).toBeLessThanOrEqual(2);
  });

  it("сводка подключений на «Обзоре» та же, что на экране «Подключения»", async () => {
    const a = api();
    const home = show(a, "home");
    await waitFor(() => expect(screen.getByTestId("conn-summary").textContent).toBe("Подключения: подключено 4 из 5."));
    home.unmount();
    show(a, "connect", "/connect");
    expect(await screen.findByRole("heading", { name: "Подключено 4 из 5" })).toBeTruthy();
  });

  it("доступ выдан, статьи в порядке: «все пройдены», блока «Нужно от вас» нет", async () => {
    show(api({ getWordPressAccess: vi.fn().mockResolvedValue({ status: "connected" }), getPublishConnection: vi.fn().mockResolvedValue(pcStub("connected", "wordpress")), listArticles: vi.fn().mockResolvedValue([{ ...approvedNoAccess, publish_target: { ready: true, kind: "wordpress", reason: null } }]) }), "home");
    await screen.findByText("Все обязательные шаги запуска пройдены.");
    expect(screen.queryByRole("heading", { name: "Нужно от вас" })).toBeNull();
    // Обязательные шаги пройдены: вместо карточки запуска одна строка «Подключения: ...» со ссылкой (B14.11), шагов нет.
    expect(document.querySelector('[data-launch="line"]')).toBeTruthy();
    expect(document.querySelector("[data-step]")).toBeNull();
    expect(screen.getByTestId("conn-summary").textContent).toBe("Подключения: все подключено.");
    expect(screen.getByRole("link", { name: "Все подключения" }).getAttribute("href")).toBe("/connect");
  });

  it("ответ о доступе не получен: «нет данных» по имени шага, не «все пройдены» и не «не выдан»", async () => {
    show(api({ getWordPressAccess: vi.fn().mockRejectedValue(new Error("сбой")), getPublishConnection: vi.fn().mockRejectedValue(new Error("сбой")), listArticles: vi.fn().mockResolvedValue([]) }), "home");
    await screen.findByText("Нет данных: Подключение блога.");
    expect(launch().getByText("Состояние доступа получить не удалось")).toBeTruthy();
    // Обязательный шаг без данных: просим открыть и проверить.
    const need = screen.getByRole("heading", { name: "Нужно от вас" }).closest("section")!;
    expect(within(need).getByText("Подключение блога")).toBeTruthy();
  });

  it("сбой списка статей: шапка говорит «нет данных о статьях», а не «все пройдены»", async () => {
    show(api({ getWordPressAccess: vi.fn().mockResolvedValue({ status: "connected" }), getPublishConnection: vi.fn().mockResolvedValue(pcStub("connected", "wordpress")), listArticles: vi.fn().mockRejectedValue(new Error("сбой")) }), "home");
    await screen.findByText("Нет данных о статьях.");
    expect(screen.queryByText(/Все обязательные шаги запуска пройдены/)).toBeNull();
  });

  it("на «Обзоре» нет второго списка подключений: только сводка и ссылка «Все подключения»", async () => {
    show(api(), "home");
    await screen.findByTestId("conn-summary");
    expect(screen.queryByRole("heading", { name: "Подключения" })).toBeNull();
    expect(document.querySelectorAll("[data-service]")).toHaveLength(0);
    expect(screen.getByRole("link", { name: "Все подключения" }).getAttribute("href")).toBe("/connect");
  });

  it("доступ WordPress пропущен, статей нет: не «все пройдены», шапка и «Нужно от вас» говорят, что статьи не будут выходить", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["access"]');
    show(api({ listArticles: vi.fn().mockResolvedValue([]) }), "home");
    await screen.findByText("Статьи не будут выходить: пропущен шаг «Подключение блога».");
    expect(screen.queryByText(/Все обязательные шаги запуска пройдены/)).toBeNull();
    const need = screen.getByRole("heading", { name: "Нужно от вас" }).closest("section")!;
    expect(within(need).getByText("Подключение блога")).toBeTruthy();
    expect(within(need).getByText(/статьи на сайт не выйдут/)).toBeTruthy();
    // Пропущенный шаг публикации большую карточку не держит (B14.11): о нем говорят шапка и «Нужно от вас», карточка свернута в строку.
    expect(document.querySelector('[data-launch="line"]')).toBeTruthy();
    expect(screen.getByTestId("conn-summary").textContent).toMatch(/пропущено: 1/);
  });

  it("сбой ответа о доступе при пропуске: одно утверждение «Пропущено», без «нет данных»", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["access"]');
    show(api({ getWordPressAccess: vi.fn().mockRejectedValue(new Error("сбой")), getPublishConnection: vi.fn().mockRejectedValue(new Error("сбой")), listArticles: vi.fn().mockResolvedValue([]) }), "home");
    await screen.findByText("Статьи не будут выходить: пропущен шаг «Подключение блога».");
    expect(screen.queryByText(/Нет данных/)).toBeNull();
    expect(screen.queryByText("Состояние доступа получить не удалось")).toBeNull();
  });

  it("блог пропущен у сайта не на WordPress: то же, шаг блога", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["blog"]');
    const tilda: Me = { ...lida, site: { ...lida.site!, engine: "tilda", blog_place: "subdomain" } };
    show(api({ me: vi.fn().mockResolvedValue(tilda), listArticles: vi.fn().mockResolvedValue([]) }), "home");
    await screen.findByText("Статьи не будут выходить: пропущен шаг «Блог для публикации статей».");
    expect(screen.getByRole("heading", { name: "Нужно от вас" })).toBeTruthy();
  });

  it("метка шага блога у сайта не на WordPress из строки «Блог» на «Подключениях»: «В процессе», пока домен ждет проверки", async () => {
    const tilda: Me = { ...lida, site: { ...lida.site!, engine: "tilda", blog_place: "subdomain" } };
    show(api({ me: vi.fn().mockResolvedValue(tilda), getBlog: vi.fn().mockResolvedValue({ configured: true, state: "unverified", host: "blog.lida.example" }), listArticles: vi.fn().mockResolvedValue([]) }), "home");
    await waitFor(() => expect(within(document.querySelector('[data-step="access"]') as HTMLElement).getByText("В процессе")).toBeTruthy());
  });

  it("ответ о доступе еще идет: шапка «Загружаем…» и блока «Нужно от вас» нет (не мигает шагом без данных)", async () => {
    show(api({ getWordPressAccess: vi.fn(() => new Promise(() => {})), listArticles: vi.fn().mockResolvedValue([]) }), "home");
    await screen.findByText("Загружаем…", { selector: "p, div, span" });
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByRole("heading", { name: "Нужно от вас" })).toBeNull();
    expect(screen.queryByText(/Нет данных/)).toBeNull();
  });

  it("ответ о блоге еще идет: так же", async () => {
    const tilda: Me = { ...lida, site: { ...lida.site!, engine: "tilda", blog_place: "subdomain" } };
    show(api({ me: vi.fn().mockResolvedValue(tilda), getBlog: vi.fn(() => new Promise(() => {})), listArticles: vi.fn().mockResolvedValue([]) }), "home");
    await screen.findByRole("heading", { level: 1 });
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByRole("heading", { name: "Нужно от вас" })).toBeNull();
  });

  it.each(["off", "hold"] as const)("публикатор %s: причина названа один раз, без второй строки «еще настраиваем»", async (publisher) => {
    show(api({
      getWordPressAccess: vi.fn().mockResolvedValue({ status: "connected" }),
      getPublishConnection: vi.fn().mockResolvedValue({ ...pcStub("connected", "wordpress"), publisher }),
      listArticles: vi.fn().mockResolvedValue([]),
    }), "home");
    const note = await screen.findByTestId("home-publish-notes");
    const reason = publisher === "off" ? "Автоматическая публикация статей сейчас не работает" : "Автопубликация остановлена после восстановления базы";
    await waitFor(() => expect(note.textContent).toContain(reason));
    expect(note.textContent).toContain("От вас ничего не нужно");
    expect(note.textContent).not.toContain("Публикатор Echo AI");
    expect(note.textContent).not.toContain("еще настраиваем мы");
  });

  it("Тильду настраиваем мы: строка «еще настраиваем» остается, плашка не пустая", async () => {
    const tilda: Me = { ...lida, site: { ...lida.site!, engine: "tilda" } };
    show(api({ me: vi.fn().mockResolvedValue(tilda), getPublishConnection: vi.fn().mockResolvedValue({ ...pcStub("team_pending", "tilda"), publisher: "off" }), listArticles: vi.fn().mockResolvedValue([]) }), "home");
    const note = await screen.findByTestId("home-publish-notes");
    await waitFor(() => expect(note.textContent).toContain("еще настраиваем"));
  });
});
