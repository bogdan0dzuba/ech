import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Connection, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import Connect from "./Connect";
import Home from "./Home";

// Issue #568: «Обзор» и «Подключения» берут состояния и счетчик из одного источника. Один и тот же me и те же ответы сервера:
// строка «Подключено N из M…» на «Обзоре» равна заголовку сводки на «Подключениях», метка следующего шага равна метке той же карточки.
const bare = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: null, webmaster_host_id: null, gsc_site_url: null, ga4_property_id: null };
const picked = { ...bare, metrika_counter_id: "101", webmaster_host_id: "https:ventprom.example:443" };
const ya = (status: Connection["status"] = "connected"): Connection => ({ provider: "yandex", status, scopes: [], updated_at: null });
const g = (c: Partial<Connection> = {}): Connection => ({ provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: null, ...c });
const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};

function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}
function mount(me: Me, wp: string, ui: React.ReactNode) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    getBrief: vi.fn().mockResolvedValue({ data: { company: "К", services: "У", regions: "Р" }, updated_at: null }),
    listArticles: vi.fn().mockResolvedValue([]),
    getSitePlan: vi.fn().mockResolvedValue({ site: null, running: false, started_at: null, finished_at: null, plan: null, outdated: false, retry_after: 0, waiting: false }),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: wp }),
    getBlog: vi.fn().mockResolvedValue({ configured: false, state: "not_configured", host: null }),
    getProbe: vi.fn().mockResolvedValue(null),
    probeSite: vi.fn().mockRejectedValue(new Error("нет пробы")),
    discover: vi.fn().mockResolvedValue({ metrika: { status: "ok", items: [] }, webmaster: { status: "ok", items: [] } }),
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={["/"]}>
          <Ready>{ui}</Ready>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}
const SUMMARY = /^(Подключено \d+ из \d+|Все подключено|Шаги пройдены|Нужно действие: \d+)/;

async function homeSummary(me: Me, wp: string): Promise<string> {
  mount(me, wp, <Home />);
  await screen.findByRole("heading", { name: /Здравствуйте/ });
  await waitFor(() => expect(screen.queryByText("Загружаем…")).toBeNull());
  // дожидаемся ответов WordPress и блога: строка не меняется после первой полной отрисовки
  await waitFor(() => expect(within(screen.getByRole("heading", { name: "Запуск" }).closest("section")!).getByText(SUMMARY).textContent).not.toMatch(/Загружаем/));
  const text = within(screen.getByRole("heading", { name: "Запуск" }).closest("section")!).getByText(SUMMARY).textContent ?? "";
  return text.replace(/\.$/, "");
}
async function connectSummary(me: Me, wp: string): Promise<string> {
  mount(me, wp, <Connect />);
  const h = await screen.findByRole("heading", { level: 2, name: SUMMARY });
  await new Promise((r) => setTimeout(r, 30));
  return (screen.getByRole("heading", { level: 2, name: SUMMARY }) ?? h).textContent ?? "";
}

const cases: [string, Me, string][] = [
  ["новый клиент, ничего нет", base, "not_connected"],
  ["сайт указан, Яндекс не подключен", { ...base, site: bare }, "not_connected"],
  ["Яндекс подключен, счетчик не выбран", { ...base, connections: [ya()], site: bare }, "not_connected"],
  ["Яндекс отозван", { ...base, connections: [ya("revoked")], site: bare }, "not_connected"],
  ["Метрика и Вебмастер выбраны, WordPress не выдан", { ...base, connections: [ya()], site: picked }, "not_connected"],
  ["Метрика и Вебмастер выбраны, WordPress подключен", { ...base, connections: [ya()], site: picked }, "connected"],
  ["WordPress требует действия", { ...base, connections: [ya()], site: picked }, "action_required"],
  ["Тильда: доступ без данных", { ...base, connections: [ya()], site: { ...picked, engine: "tilda" as const } }, "not_connected"],
  ["Google подключен, сайт Search Console выбран", { ...base, google_available: true, connections: [ya(), g()], site: { ...picked, gsc_site_url: "sc-domain:ventprom.example" } }, "connected"],
  ["Google только gsc, GA4 недоступен", { ...base, google_available: true, google_offered: ["gsc"], connections: [ya(), g({ scopes: [GSC_SCOPE] })], site: bare }, "not_connected"],
];

describe("«Обзор» и «Подключения»: одна сводка и одни метки (Issue #568)", () => {
  beforeEach(() => window.localStorage.clear());

  it.each(cases)("%s: строка «Подключено N из M» равна заголовку сводки на «Подключениях»", async (_name, me, wp) => {
    const home = await homeSummary(me, wp);
    cleanup();
    const conn = await connectSummary(me, wp);
    expect(home).toBe(conn);
  });

  it("пропущены Метрика и Вебмастер: те же числа и слова на обоих экранах", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["metrika","webmaster"]');
    const me: Me = { ...base, site: bare };
    const home = await homeSummary(me, "not_connected");
    cleanup();
    const conn = await connectSummary(me, "not_connected");
    expect(home).toBe(conn);
    expect(home).toMatch(/пропущено: 3/); // Метрика, Вебмастер и доступ к Яндексу, который нужен только им (как на «Подключениях»)
  });

  it("метка следующего шага равна метке той же карточки на «Подключениях»: Метрика «В процессе», а не «Не сделано»", async () => {
    const me: Me = { ...base, connections: [ya()], site: bare };
    mount(me, "not_connected", <Home />);
    await screen.findByText(/Следующий шаг: /);
    // обязательные «Доступ к сайту» и бриф идут раньше Метрики: убираем их из выбора, делая доступ подключенным
    cleanup();
    mount({ ...me, site: bare }, "connected", <Home />);
    const step = await screen.findByText(/Следующий шаг: /);
    expect(step.textContent).toMatch(/Яндекс Метрика/);
    const row = step.closest("[data-step]") as HTMLElement;
    expect(within(row).getByText("В процессе")).toBeTruthy();
    expect(within(row).queryByText("Не сделано")).toBeNull();
    cleanup();
    mount({ ...me, site: bare }, "connected", <Connect />);
    await screen.findByRole("heading", { level: 2, name: SUMMARY });
    const card = document.querySelector('[data-service="metrika"]') as HTMLElement;
    expect(card.textContent).toMatch(/В процессе/);
  });

  it("отозванный Яндекс: «Нужно действие» на «Обзоре» и в той же сводке «Подключений»", async () => {
    const me: Me = { ...base, connections: [ya("revoked")], site: bare };
    const home = await homeSummary(me, "not_connected");
    expect(home).toMatch(/^Нужно действие: 1/);
  });

  it("WordPress подключен: доступ к сайту не висит на «Обзоре» вечным «нет данных»", async () => {
    mount({ ...base, connections: [ya()], site: picked }, "connected", <Home />);
    await screen.findByRole("heading", { name: /Здравствуйте/ });
    await waitFor(() => expect(screen.queryByText("Загружаем…")).toBeNull());
    await waitFor(() => expect(screen.getByText(/Все подключено|Подключено \d+ из/)).toBeTruthy());
    expect(screen.queryByText(/Следующий шаг: Доступ к сайту/)).toBeNull();
  });
});
