import { render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Connection, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import Home from "./Home";

const site = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: null, webmaster_host_id: null, gsc_site_url: null, ga4_property_id: null };
const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site,
};
const google = (c: Partial<Connection> = {}): Connection => ({ provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: null, ...c });

function Ready() {
  const { state } = useSession();
  const loc = useLocation();
  if (state.status !== "ready") return null;
  return (
    <>
      <span data-testid="search">{loc.search}</span>
      <Home />
    </>
  );
}
async function show(me: Me, path = "/") {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    getBrief: vi.fn().mockResolvedValue({ data: {}, updated_at: null }),
    listArticles: vi.fn().mockResolvedValue([]),
    getSitePlan: vi.fn().mockResolvedValue({ site: null, running: false, started_at: null, finished_at: null, plan: null, outdated: false, retry_after: 0, waiting: false }),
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
  await screen.findByRole("heading", { name: /Здравствуйте/ });
}

describe("обзор: возврат из Google и шаги запуска", () => {
  it("?connected=google при полном согласии: подключено, выберите сайт и ресурс, параметры убраны", async () => {
    await show({ ...base, google_available: true, connections: [google()] }, "/?connected=google");
    await screen.findByText(/Google подключен\. Теперь выберите сайт Search Console и ресурс GA4/);
    await waitFor(() => expect(screen.getByTestId("search").textContent).toBe(""));
  });

  it("?connected=google при одном праве: честно «частично», какого сервиса нет", async () => {
    await show({ ...base, google_available: true, connections: [google({ scopes: [GA4_SCOPE] })] }, "/?connected=google");
    await screen.findByText(/Google подключен частично\. Выдан доступ только к GA4/);
  });

  it("?connected=google, а сервер говорит «нужно действие»: не пишем «подключен»", async () => {
    await show({ ...base, google_available: true, connections: [google({ status: "action_required", reason: "no_refresh_token" })] }, "/?connected=google");
    await screen.findByText(/в течение часа/);
    expect(screen.queryByText(/Google подключен\./)).toBeNull();
  });

  it("?connect_error=denied&provider=google: текст про Google, не про Яндекс, оба параметра убраны", async () => {
    await show({ ...base, google_available: true }, "/?connect_error=denied&provider=google");
    await screen.findByText(/Вы не дали доступ в Google/);
    await waitFor(() => expect(screen.getByTestId("search").textContent).toBe(""));
  });

  it("?connect_error=denied без provider остается ошибкой Яндекса", async () => {
    await show(base, "/?connect_error=denied");
    await screen.findByText(/Вы не дали доступ в Яндексе/);
  });

  it("?connected=1 остается подключением Яндекса", async () => {
    await show(base, "/?connected=1");
    await screen.findByText(/Яндекс подключен/);
  });

  it("шаги по желанию помечены и не входят в «осталось до запуска»", async () => {
    await show({ ...base, google_available: true });
    expect(screen.getAllByText("По желанию").length).toBe(4);
    expect(screen.getByText(/Подключений по желанию осталось: 4, для начала работы они не нужны/)).toBeTruthy();
    expect(screen.getByText("Google Search Console")).toBeTruthy();
    expect(screen.getByText("Google Analytics 4 (GA4)")).toBeTruthy();
  });

  it("Google не настроен: ни шагов, ни строки в «Подключениях», ни «скоро»", async () => {
    await show(base);
    expect(screen.queryByText(/Google/)).toBeNull();
    expect(screen.getAllByText("По желанию").length).toBe(2);
  });

  it("пропуск Google один: в шапке «Пропущено: 1», как и в блоке «Подключения»", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c", '["google"]');
    await show({ ...base, google_available: true });
    expect(screen.getByText(/Пропущено: 1, подключить можно позже/)).toBeTruthy();
    expect(screen.getByText(/пропущено: 1\./)).toBeTruthy();
    window.localStorage.clear();
  });

  it("сервер предлагает только Search Console: шаг GA4 «Пока недоступно», в «осталось по желанию» не входит", async () => {
    await show({ ...base, google_available: true, google_offered: ["gsc"], connections: [google({ scopes: [GSC_SCOPE] })] });
    expect(screen.getByText("Пока недоступно")).toBeTruthy();
    expect(screen.getByText(/Пока подключаем только Search Console, GA4 появится позже/)).toBeTruthy();
    expect(screen.queryByText(/отметьте оба права/)).toBeNull();
    // у недоступного шага нет кнопки «Открыть»: шаг Google для GA4 ничего не предложит
    expect(screen.getByText("Google Analytics 4 (GA4)").closest("li")!.querySelector("a")).toBeNull();
  });

  it("сервер предлагает только Search Console, GA4 выдан раньше: шаг GA4 обычный, «пока подключаем только» не пишем", async () => {
    await show({ ...base, google_available: true, google_offered: ["gsc"], connections: [google()] });
    expect(screen.queryByText("Пока недоступно")).toBeNull();
    expect(screen.queryByText(/Пока подключаем только/)).toBeNull();
    expect(screen.getAllByText("Выберите в мастере подключения").length).toBe(2);
  });

  it("?connected=google при gsc: GA4 выдан раньше, текст возврата зовет выбрать и сайт, и ресурс", async () => {
    await show({ ...base, google_available: true, google_offered: ["gsc"], connections: [google()] }, "/?connected=google");
    await screen.findByText(/Теперь выберите сайт Search Console и ресурс GA4/);
  });

  it("gsc и «нужно действие», выдан только Search Console: GA4 не «Нужно действие» и не в оставшихся, у него нет «Открыть»", async () => {
    await show({ ...base, google_available: true, google_offered: ["gsc"], connections: [google({ status: "action_required", reason: "refresh_rejected", scopes: [GSC_SCOPE] })] });
    const steps = screen.getByRole("heading", { name: "Запуск" }).closest("section")!;
    expect(within(steps).getAllByText("Нужно действие").length).toBe(1);
    expect(within(steps).getByText("Пока недоступно")).toBeTruthy();
    // Метрика, Вебмастер и Search Console; GA4 не считается
    expect(screen.getByText(/Подключений по желанию осталось: 3,/)).toBeTruthy();
    const ga4 = screen.getByText("Google Analytics 4 (GA4)").closest("li")!;
    expect(ga4.querySelector("a")).toBeNull();
  });

  it("на главной подсказка про невыбранный ресурс GA4 без кнопки «Изменить»: владельцу место, участнику без призыва", async () => {
    const me: Me = { ...base, google_available: true, connections: [google()], site: { ...site, gsc_site_url: "sc-domain:ventprom.example" } };
    await show(me);
    expect(screen.getByText(/GA4: ресурс не выбран, выбрать можно в «Подключениях», шаг Google/)).toBeTruthy();
    expect(screen.queryByText(/Изменить/)).toBeNull();
  });

  it("на главной участник видит «ресурс не выбран» без призыва", async () => {
    const me: Me = { ...base, membership_role: "member", google_available: true, connections: [google()], site: { ...site, gsc_site_url: "sc-domain:ventprom.example" } };
    await show(me);
    expect(screen.getByText(/GA4: ресурс не выбран/)).toBeTruthy();
    expect(screen.queryByText(/выбрать можно/)).toBeNull();
  });
});
