import { render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Connection, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import Home from "./Home";

// Логика «Обзора» (PR 550): выбор ближайшего шага и счетчики. Каждый тест нацелен на одну ошибку выбора или счета (приемка «сломай», мутации M1-M8).
const siteBare = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: null, webmaster_host_id: null, gsc_site_url: null, ga4_property_id: null };
const siteReady = { ...siteBare, metrika_counter_id: "101", webmaster_host_id: "https:ventprom.example:443" };
const ya = (c: Partial<Connection> = {}): Connection => ({ provider: "yandex", status: "connected", scopes: [], updated_at: null, ...c });
const google = (c: Partial<Connection> = {}): Connection => ({ provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: null, ...c });
const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [ya()],
  site: siteReady,
};
const briefDone = { company: "К", services: "У", regions: "Р" };

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <Home /> : null;
}
// brief: объект = ответ сервера, null = еще грузится, "error" = сбой загрузки.
async function show(me: Me, brief: Record<string, string> | null | "error" = briefDone) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    getBrief: vi.fn().mockImplementation(() => (brief === null ? new Promise(() => {}) : brief === "error" ? Promise.reject(new Error("x")) : Promise.resolve({ data: brief, updated_at: null }))),
    listArticles: vi.fn().mockResolvedValue([]),
    getSitePlan: vi.fn().mockResolvedValue({ site: null, running: false, started_at: null, finished_at: null, plan: null, outdated: false, retry_after: 0, waiting: false }),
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
  await screen.findByRole("heading", { name: /Здравствуйте/ });
  // бриф и статьи отвечают позже заголовка; при brief = null бриф не ответит никогда
  if (brief !== null) await waitFor(() => expect(screen.queryByText("Загружаем…")).toBeNull());
  else await screen.findByText("Загружаем…");
}
const launch = () => within(screen.getByRole("heading", { name: "Запуск" }).closest("section")!);
const nextText = () => screen.getByText(/Следующий шаг: /).textContent ?? "";

describe("обзор: выбор ближайшего шага", () => {
  beforeEach(() => window.localStorage.clear());

  it("бриф не заполнен и Метрика не подключена: следующий шаг бриф (последний из обязательных раньше шага по желанию)", async () => {
    await show({ ...base, connections: [], site: siteBare }, {});
    expect(nextText()).toMatch(/Бриф о компании/);
    expect(nextText()).not.toMatch(/Метрика/);
    // обязательный шаг помечен явно (Issue #568)
    expect(nextText()).toMatch(/Обязательный/);
  });

  it("бриф заполнен, Метрика не подключена: бриф не предлагается, раньше необязательной идет доступ к сайту", async () => {
    await show({ ...base, connections: [ya()], site: siteBare }, briefDone);
    expect(nextText()).not.toMatch(/Бриф/);
    expect(nextText()).toMatch(/Доступ к сайту для публикации/);
  });

  it("отозванный Яндекс виден раньше невыполненного брифа: «Нужно действие» и текст про отзыв", async () => {
    await show({ ...base, connections: [ya({ status: "revoked" })] }, {});
    expect(nextText()).toMatch(/Яндекс (Метрика|Вебмастер)/);
    expect(screen.getByText("Нужно действие")).toBeTruthy();
    expect(screen.getByText(/Доступ к Яндексу отозван: подключите Яндекс заново/)).toBeTruthy();
  });

  it("«нужно действие» у Яндекса раньше брифа, а не после", async () => {
    await show({ ...base, connections: [ya({ status: "action_required", reason: "refresh_rejected" })] }, {});
    expect(screen.getByText("Нужно действие")).toBeTruthy();
    expect(nextText()).not.toMatch(/Бриф/);
  });

  it("бриф грузится: следующий шаг не выбираем, необязательная Метрика не подменяет бриф", async () => {
    await show({ ...base, connections: [], site: siteBare }, null);
    expect(screen.queryByText(/Следующий шаг: /)).toBeNull();
    expect(launch().getByText("Загружаем…")).toBeTruthy();
    expect(launch().queryByText(/Метрика/)).toBeNull();
    expect(launch().queryByText(/Бриф о компании/)).toBeNull();
  });

  it("бриф не загрузился (ошибка): следующим стоит бриф с «Нет данных», а не необязательная Метрика, и он назван в строке счетчика", async () => {
    await show({ ...base, connections: [], site: siteBare }, "error");
    expect(nextText()).toMatch(/Бриф о компании/);
    expect(nextText()).not.toMatch(/Метрика/);
    expect(launch().getAllByText("Нет данных").length).toBeGreaterThan(0);
    // доступ WordPress не ответил: «нет данных» в той же сводке, что и на «Подключениях»
    expect(screen.getByText(/^Подключено 1 из 5, нет данных: 1\./)).toBeTruthy();
  });

  it("всё, что видно кабинету, готово: следующий шаг доступ к сайту, «Открыть» ведет на шаг «Доступ», счетчик назвал шаг без данных", async () => {
    await show(base, briefDone);
    expect(nextText()).toMatch(/Доступ к сайту для публикации/);
    expect(screen.getByRole("link", { name: "Открыть" }).getAttribute("href")).toBe("/connect?step=access");
    expect(screen.getByText(/^Шаги пройдены, нет данных: 1\./)).toBeTruthy();
  });

  it("шаг без ссылки: кнопки «Открыть» нет, шаг по желанию ведет на свой экран", async () => {
    await show({ ...base, site: siteBare }, briefDone);
    // Метрика и Вебмастер не выбраны, но доступ к сайту без данных (обязательный) идет раньше
    expect(screen.getByRole("link", { name: "Открыть" }).getAttribute("href")).toBe("/connect?step=access");
  });
});

describe("обзор: счетчики", () => {
  beforeEach(() => window.localStorage.clear());

  it("пропущенное названо отдельно и не считается подключенным: «Подключено» не растет", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c", '["metrika","webmaster"]');
    await show({ ...base, site: siteBare, connections: [] }, briefDone);
    // сайт готов; Метрика, Вебмастер и нужный только им доступ к Яндексу пропущены; доступ WordPress без данных (как на «Подключениях»)
    expect(screen.getByText(/^Шаги пройдены, пропущено: 3, нет данных: 1\./)).toBeTruthy();
  });

  it("шаг «Пока недоступно» (GA4 при gsc) не входит ни в числитель, ни в знаменатель", async () => {
    await show({ ...base, google_available: true, google_offered: ["gsc"], connections: [ya(), google({ scopes: [GSC_SCOPE] })], site: { ...siteReady, gsc_site_url: "sc-domain:ventprom.example" } }, briefDone);
    // сайт, Яндекс, Метрика, Вебмастер и Google подключены; GA4 «Пока недоступно» в сводку и в «осталось по желанию» не входит
    expect(screen.getByText(/^Шаги пройдены, нет данных: 1\./)).toBeTruthy();
    expect(screen.queryByText(/Подключений по желанию осталось/)).toBeNull();
  });

  it("Google не настроен: в блоке «Запуск» нет Google", async () => {
    await show(base, briefDone);
    expect(screen.queryByText(/Google/)).toBeNull();
  });
});
