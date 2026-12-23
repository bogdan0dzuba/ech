import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Home from "./Home";
import { homeStubs } from "./homeStubs";

const me: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
  site: { url: "https://ventprom.example", engine: "tilda", blog_place: "subdomain", metrika_counter_id: null, webmaster_host_id: null },
};
function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <Home /> : null;
}
async function show(meOver: Me = me, over: Record<string, unknown> = {}) {
  const api = {
    ...homeStubs(),
    me: vi.fn().mockResolvedValue(meOver),
    getBrief: vi.fn().mockResolvedValue({ data: { company: "К", services: "У", regions: "Р" }, updated_at: null }),
    listArticles: vi.fn().mockResolvedValue([]),
    getSitePlan: vi.fn().mockResolvedValue({ site: null, running: false, started_at: null, finished_at: null, plan: null, outdated: false, retry_after: 0, waiting: false }),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { level: 1 });
  // Пока идут ответы (бриф, доступ, блог), Главная не решает, показывать ли карточку запуска (не мигает): ждем решения.
  await waitFor(() => expect(document.querySelector('[data-launch="loading"]')).toBeNull());
}

describe("обзор и пропущенные подключения (Issue #437)", () => {
  beforeEach(() => window.localStorage.clear());

  it("пропущенные Метрика и Вебмастер помечены в списке шагов и не считаются «осталось»", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["metrika","webmaster"]');
    await show();
    // Шапка зависит от загрузки анкеты: ждем итог после ее загрузки (без данных остается только блог: getBlog в тесте нет,
    // шаг назван по имени, Issue #568), потом проверяем, что пропущенное не попало в «осталось».
    await screen.findByText("Нет данных: Блог для публикации статей.");
    expect(screen.queryByText(/Осталось шагов до запуска/)).toBeNull();
    expect(screen.getAllByText("Пропущено").length).toBeGreaterThanOrEqual(2);
  });

  it("счетчик и сайт ведет «Настройка сайта»: шаги зовут к ее карточке, а сделанное нами не просим (Issue #1206)", async () => {
    const linked: Me = { ...me, connections: [{ provider: "yandex", status: "connected", scopes: ["metrika:write", "webmaster:verify"], updated_at: null, delegated: true }] };
    const setup = {
      site: me.site!.url, host: "ventprom.example", status: "active", busy: false, held: false, yandex: true, channel: "tilda", offer: { version: "1", actions: [] }, steps: {}, values: {}, journal: [],
      consent: { at: null, version: "1", actions: ["counter_create", "webmaster_add"], source: "owner" }, needs: [{ code: "check_account", reason: null, counters: [], url: null, connected: false, link: true }],
    };
    await show(linked, { getSiteSetup: vi.fn().mockResolvedValue(setup) });
    const step = () => document.querySelector('[data-step="metrika"]')!;
    await waitFor(() => expect(step().textContent).toContain("Счетчик найдем или создадим сами. Подтвердите, что доступ дал клиент"));
    expect(step().querySelector("a")!.getAttribute("href")).toBe("/connect#site-setup");
    expect(step().querySelector("a")!.textContent).toBe("Что сделать");
  });

  it("сотруднику «Обзор» называет шаг «Моих сайтов»; без ответа сервера прежний порядок (№1206, замечание 16)", async () => {
    const staff = { ...me, platform_role: "admin", projects: [{ id: "c1", name: "ВентПром", role: "owner", site_url: me.site!.url }] } as Me;
    const row = { id: "c1", group: "act", next: { code: "fill_company", who: "me", reason: null, count: null, date: null }, package: null, visits: null, services: {}, report: null, articles: { published: 0, in_review: 0 } };
    await show(staff, { siteSummary: vi.fn().mockResolvedValue(row) });
    expect(await screen.findByText("Не заполнены сведения о компании")).toBeTruthy();
    expect(screen.getAllByRole("link", { name: "Заполнить" }).length).toBe(1);
    cleanup();
    await show(staff, { siteSummary: vi.fn().mockRejectedValue(new Error("сбой")) });
    await waitFor(() => expect(document.querySelector("[data-need]")).not.toBeNull());
    expect(screen.queryByText("Не заполнены сведения о компании")).toBeNull();
  });

  describe("рядом с шагом «Моих сайтов» (№1206)", () => {
    const summary = (code: string, group = "act", reason: string | null = null) => vi.fn().mockResolvedValue({ id: "c1", group, next: { code, who: "me", reason, count: null, date: null }, package: null, visits: null, services: {}, report: null, articles: { published: 0, in_review: 0 } });
    const staffOf = (site: Me["site"]) => ({ ...me, site, platform_role: "admin", projects: [{ id: "c1", name: "ВентПром", role: "owner", site_url: site?.url ?? null }] }) as Me;

    it("адреса нет: просим его один раз", async () => {
      await show(staffOf(null), { siteSummary: summary("add_site") });
      expect(await screen.findByRole("link", { name: "Подключить сайт" })).toBeTruthy();
      expect(screen.queryByText("Адрес сайта не указан")).toBeNull();
    });

    it.each([["no_access", "act", null, /Работы стоят: у проекта нет допуска/], ["publish_problem", "act", null, /Публикация статьи не прошла/], ["wait_access", "wait", "expired", /попросите войти еще раз/]])("%s: помеха названа и без кнопки, «продолжает работу сам» не пишем", async (code, group, reason, said) => {
      await show(staffOf(me.site), { siteSummary: summary(code, group, reason) });
      await waitFor(() => expect(document.querySelector('[data-need="next"]')?.textContent).toMatch(said));
      expect(document.querySelectorAll('[data-need="next"] a')).toHaveLength(code === "wait_access" ? 1 : 0);
      expect(document.body.textContent).not.toContain("продолжает работу сам");
    });

    it.each([["wait_access", "wait", "waiting", "Сейчас от вас ничего не нужно. Клиент начал вход в Яндекс, ждем доступ."], ["suspended", "stopped", null, "Работы остановлены. Работы приостановлены."], ["ok", "run", "google_missing", "Срочных дел нет. Все работает, но сайта нет в Google Search Console."]])("%s: дело не за сотрудником, «Дальше» говорит, чего ждем", async (code, group, reason, said) => {
      await show(staffOf(me.site), { siteSummary: summary(code, group, reason) });
      expect((await screen.findByTestId("home-calm")).textContent).toBe(said);
      expect(document.querySelector('[data-need="next"]')).toBeNull();
    });

    it.each(["ok", "scheduled", "queued"])("подключение сломалось у работающего сайта (%s): это дело, а не «ничего не нужно»", async (code) => {
      const broken = await summary(code, "run")();
      await show(staffOf(me.site), { siteSummary: vi.fn().mockResolvedValue({ ...broken, services: { telegram: "act" } }) });
      await waitFor(() => expect(document.querySelector('[data-need="next"]')?.textContent).toContain("Telegram: нужно действие"));
      expect(screen.queryByTestId("home-calm")).toBeNull();
    });

    it("готовая статья, которая не выйдет, видна отдельной строкой; о площадке говорит сам шаг: второй раз не пишем", async () => {
      const article = { id: "a", slug: "a", title: "А", status: "approved", publish_at: null, updated_at: "2026-12-16T00:00:00Z", publish_target: { ready: false, kind: "blog", reason: "no_access" } };
      const listArticles = vi.fn().mockResolvedValue([article]);
      await show(staffOf(me.site), { listArticles, siteSummary: summary("ask_access") });
      expect(await screen.findByText("1 готовая статья не выйдет")).toBeTruthy();
      expect(screen.getByText("Нет доступа к Яндексу")).toBeTruthy();
      cleanup();
      await show(staffOf(me.site), { listArticles, siteSummary: summary("publish_action_required") });
      expect(await screen.findByText("Некуда публиковать статьи")).toBeTruthy();
      expect(screen.queryByText("1 готовая статья не выйдет")).toBeNull();
    });
  });

  it("клиенту сводка сотрудника не запрашивается", async () => {
    const siteSummary = vi.fn();
    await show(me, { siteSummary });
    expect(siteSummary).not.toHaveBeenCalled();
  });

  it("без пометок про пропуск ничего не сказано", async () => {
    await show();
    expect(screen.queryByText(/Пропущено: /)).toBeNull();
  });

  it("права на сайт Вебмастера не подтверждены: «Обзор» не называет Вебмастер подключенным (Issue #454)", async () => {
    await show({ ...me, site: { ...me.site!, engine: "wordpress", metrika_counter_id: "1", webmaster_host_id: "https:ventprom.example:443", webmaster_rights: "needs_confirm" } });
    expect(screen.getAllByText(/Нет доступа к данным сайта в Вебмастере/).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText(/ventprom\.example:443/)).toBeNull();
  });
});
