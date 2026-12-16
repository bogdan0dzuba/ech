import { render, screen, waitFor } from "@testing-library/react";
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
// brief: null = ответ по брифу еще не пришел.
async function show(me: Me, path = "/", brief: Record<string, string> | null = {}) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    getBrief: vi.fn().mockImplementation(() => (brief === null ? new Promise(() => {}) : Promise.resolve({ data: brief, updated_at: null }))),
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
  // бриф и статьи отвечают позже заголовка
  if (brief !== null) await waitFor(() => expect(screen.queryByText("Загружаем…")).toBeNull());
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

  it("на «Обзоре» один ближайший шаг, а не список из восьми: остальное в «Подключениях»", async () => {
    await show({ ...base, google_available: true });
    expect(screen.getAllByText(/Следующий шаг:/).length).toBe(1);
    expect(screen.queryByText("Google Search Console")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Подключения" })).toBeNull();
    expect(screen.getByRole("link", { name: "Все подключения" }).getAttribute("href")).toBe("/connect");
  });

  it("«Следующий шаг»: обязательный раньше шага по желанию", async () => {
    await show({ ...base, google_available: true, site: null });
    expect(screen.getByText(/Следующий шаг: /).textContent).not.toMatch(/Google|Метрика|Вебмастер/);
  });

  it("Google не настроен: на «Обзоре» нет ни слова про Google", async () => {
    await show(base);
    expect(screen.queryByText(/Google/)).toBeNull();
  });

  it("пропуск Google один: в шапке «Пропущено: 1», как и в блоке «Подключения»", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c", '["google"]');
    await show({ ...base, google_available: true });
    expect(screen.getByText(/Пропущено: 1, подключить можно позже/)).toBeTruthy();
    expect(screen.getByText(/Подключено \d+ из \d+, пропущено: 1/)).toBeTruthy();
    window.localStorage.clear();
  });

  it("?connected=google при gsc: GA4 выдан раньше, текст возврата зовет выбрать и сайт, и ресурс", async () => {
    await show({ ...base, google_available: true, google_offered: ["gsc"], connections: [google()] }, "/?connected=google");
    await screen.findByText(/Теперь выберите сайт Search Console и ресурс GA4/);
  });

  // Обязательный доступ к сайту не пропадает с «Обзора» (приемка PR 550): computeSteps всегда дает ему «нет данных».
  const yandexDone: Me = {
    ...base,
    connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
    site: { ...site, metrika_counter_id: "101", webmaster_host_id: "https:ventprom.example:443" },
  };
  const briefDone = { company: "К", services: "У", regions: "Р" };

  it("всё готово, кроме «нет данных» о доступе: следующим шагом остается доступ к сайту со ссылкой, а не необязательное", async () => {
    await show({ ...yandexDone, google_available: true }, "/", briefDone);
    const t = screen.getByText(/Следующий шаг: /).textContent ?? "";
    expect(t).toMatch(/Доступ к сайту для публикации/);
    expect(t).not.toMatch(/Google|Метрика|Вебмастер/);
    expect(screen.getByRole("link", { name: "Открыть" }).getAttribute("href")).toBe("/connect?step=access");
    expect(screen.getAllByText(/Нет данных/).length).toBeGreaterThan(0);
  });

  it("бриф не заполнен: следующий шаг бриф (точно не сделано), раньше доступа без данных", async () => {
    await show(yandexDone, "/", {});
    expect(screen.getByText(/Следующий шаг: /).textContent).toMatch(/Бриф о компании/);
    expect(screen.getByRole("link", { name: "Открыть" }).getAttribute("href")).toBe("/brief");
  });

  it("ответ по брифу еще не пришел: следующий шаг не выбираем, необязательная Метрика не мигает", async () => {
    await show(base, "/", null);
    expect(screen.queryByText(/Следующий шаг: /)).toBeNull();
    expect(screen.getAllByText("Загружаем…").length).toBeGreaterThan(0);
    expect(screen.queryByText(/Метрика/)).toBeNull();
  });

  it("сервер предлагает только Search Console: GA4 не входит в «Подключений по желанию осталось»", async () => {
    await show({ ...base, google_available: true, google_offered: ["gsc"], connections: [google({ scopes: [GSC_SCOPE] })] });
    // Метрика, Вебмастер и Search Console; GA4 «Пока недоступно» не считается
    expect(screen.getByText(/Подключений по желанию осталось: 3,/)).toBeTruthy();
  });
});
