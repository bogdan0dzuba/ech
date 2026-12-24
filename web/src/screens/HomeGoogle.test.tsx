import { render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Connection, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import Home from "./Home";
import { homeStubs } from "./homeStubs";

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
    ...homeStubs(),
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
  await screen.findByRole("heading", { level: 1 });
  // Пока идут ответы (бриф, доступ, блог), Главная не решает, показывать ли карточку запуска (не мигает): ждем решения.
  await waitFor(() => expect(document.querySelector('[data-launch="loading"]')).toBeNull());
}

describe("обзор: возврат из Google и шаги запуска", () => {
  afterEach(() => window.localStorage.clear());
  it("?connected=google при полном согласии: подключено, выберите сайт (GA4 выбрать не зовем, решение 802), параметры убраны", async () => {
    await show({ ...base, google_available: true, connections: [google()] }, "/?connected=google");
    await screen.findByText(/Google подключен\. Теперь выберите сайт Search Console в мастере подключения\./);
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
    expect(screen.getAllByText("По желанию").length).toBe(3);
    // Шапка называет только обязательные шаги: по желанию в «осталось» не входят.
    expect(await screen.findByText(/Для публикации статей осталось: 1 \(Бриф о компании\)\./)).toBeTruthy();
    expect(screen.getByText("Google Search Console")).toBeTruthy();
    // GA4 необязателен и по умолчанию не предлагается: шага нет, пока ресурс не выбран (решение 802)
    expect(screen.queryByText("Google Analytics 4 (GA4)")).toBeNull();
  });

  it("Google не настроен: ни шагов, ни строки в «Подключениях», ни «скоро»", async () => {
    await show(base);
    expect(screen.queryByText(/Google/)).toBeNull();
    expect(screen.getAllByText("По желанию").length).toBe(2);
  });

  it("пропуск Google один: в сводке подключений «пропущено: 1», в шапке про пропуск ни слова", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c", '["google"]');
    await show({ ...base, google_available: true });
    expect(screen.queryByText(/Пропущено: 1, подключить можно позже/)).toBeNull();
    expect(screen.getByTestId("conn-summary").textContent).toMatch(/пропущено: 1[,.]/);
  });

  it("сервер предлагает только Search Console, ресурс GA4 выбран раньше: шаг GA4 «Пока недоступно», в «осталось по желанию» не входит", async () => {
    await show({ ...base, google_available: true, google_offered: ["gsc"], connections: [google({ scopes: [GSC_SCOPE] })], site: { ...site, ga4_property_id: "5" } });
    expect(screen.getByText("Пока недоступно")).toBeTruthy();
    expect(screen.getByText(/GA4 сейчас не подключаем/)).toBeTruthy();
    expect(screen.queryByText(/отметьте оба права/)).toBeNull();
    // у недоступного шага нет кнопки «Открыть»: шаг Google для GA4 ничего не предложит
    expect(screen.getByText("Google Analytics 4 (GA4)").closest("li")!.querySelector("a")).toBeNull();
  });

  it("сервер предлагает только Search Console, GA4 выдан раньше, ресурс не выбран: шага GA4 нет, «пока подключаем только» не пишем", async () => {
    await show({ ...base, google_available: true, google_offered: ["gsc"], connections: [google()] });
    expect(screen.queryByText("Пока недоступно")).toBeNull();
    expect(screen.queryByText(/GA4 сейчас не подключаем/)).toBeNull();
    expect(screen.getAllByText("Выберите в мастере подключения").length).toBe(1);
    expect(screen.queryByText("Google Analytics 4 (GA4)")).toBeNull();
  });

  it("сайт в Google добавляем сами: выбирать его не зовем (№1206, замечание 53)", async () => {
    await show({ ...base, google_available: true, google_site_add: true, google_offered: ["gsc"], connections: [google()] });
    expect(screen.getAllByText("Закончите подключение в мастере").length).toBe(1);
  });

  it("?connected=google при gsc: GA4 выдан раньше, текст возврата зовет выбрать только сайт", async () => {
    await show({ ...base, google_available: true, google_offered: ["gsc"], connections: [google()] }, "/?connected=google");
    await screen.findByText(/Теперь выберите сайт Search Console в мастере подключения\./);
  });

  it("gsc и «нужно действие», выдан только Search Console, ресурс GA4 выбран раньше: GA4 не «Нужно действие» и не в оставшихся, у него нет «Открыть»", async () => {
    await show({ ...base, google_available: true, google_offered: ["gsc"], connections: [google({ status: "action_required", reason: "refresh_rejected", scopes: [GSC_SCOPE] })], site: { ...site, ga4_property_id: "5" } });
    const steps = screen.getByRole("heading", { name: "Запуск" }).closest("section")!.querySelector("ol")!;
    expect(within(steps).getAllByText("Нужно действие").length).toBe(1);
    // готовность аналитики называет то же действие (решение 926)
    expect(document.querySelector('[data-ready="analytics"]')!.getAttribute("data-state")).toBe("attention");
    expect(within(steps).getByText("Пока недоступно")).toBeTruthy();
    const ga4 = screen.getByText("Google Analytics 4 (GA4)").closest("li")!;
    expect(ga4.querySelector("a")).toBeNull();
  });

  it("на главной невыбранный GA4 не предлагается: ни шага, ни «Нужно от вас», ни «частично» (решение 802); без «Изменить» и второго списка", async () => {
    const me: Me = { ...base, google_available: true, connections: [google()], site: { ...site, gsc_site_url: "sc-domain:ventprom.example" } };
    await show(me);
    expect(screen.queryByText("Google Analytics 4 (GA4)")).toBeNull();
    expect(screen.queryByText(/GA4/)).toBeNull();
    expect(screen.getByTestId("conn-summary").textContent).not.toMatch(/частично/);
    expect(screen.queryByText(/Изменить/)).toBeNull();
    // Блока «Подключения» со своим списком на «Обзоре» больше нет (Issue #568): только сводка и ссылка.
    expect(screen.queryByRole("heading", { name: "Подключения" })).toBeNull();
  });
});
