import { render, screen, waitFor } from "@testing-library/react";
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
