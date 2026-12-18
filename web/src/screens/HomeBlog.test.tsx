import { render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Engine, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Home from "./Home";
import { homeStubs, pcStub } from "./homeStubs";

// Issue #567: шаг «Доступ» на «Обзоре» у сайта не на WordPress берет состояние у блога, а не «навсегда нет данных».

const meWith = (engine: Engine): Me => ({
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
  site: { url: "https://ventprom.example", engine, metrika_counter_id: null, webmaster_host_id: null, blog_place: "subdomain" },
});
function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <Home /> : null;
}
async function show(me: Me, getBlog?: ReturnType<typeof vi.fn>, brief: Record<string, string> = { company: "К", services: "У", regions: "Р" }, getPublishConnection?: ReturnType<typeof vi.fn>) {
  const api = {
    ...homeStubs(),
    me: vi.fn().mockResolvedValue(me),
    getBrief: vi.fn().mockResolvedValue({ data: brief, updated_at: null }),
    listArticles: vi.fn().mockResolvedValue([]),
    getSitePlan: vi.fn().mockResolvedValue({ site: null, running: false, started_at: null, finished_at: null, plan: null, outdated: false, retry_after: 0, waiting: false }),
    getBlog: getBlog ?? vi.fn().mockResolvedValue({ configured: false, state: "not_configured", host: null }),
    getPublishConnection: getPublishConnection ?? vi.fn().mockResolvedValue(pcStub("action_required", "blog", { reason: "place_unknown", fix: "place_unknown" })),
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
  // Пока идут ответы (бриф, доступ, блог), Главная не решает, показывать ли карточку запуска (не мигает): ждем решения.
  await waitFor(() => expect(document.querySelector('[data-launch="loading"]')).toBeNull());
  return api;
}
// Список шагов: тот же шаг может стоять и в блоке «Нужно от вас» (Issue #568).
function steps() {
  return within(screen.getByRole("heading", { name: "Запуск" }).closest("section")!);
}

describe("«Обзор»: шаг публикации у сайта не на WordPress", () => {
  beforeEach(() => window.localStorage.clear());

  it("запрашивает блог; готовый блог в карточке запуска не повторяется", async () => {
    // Бриф не заполнен: карточка запуска со шагами на месте (у запущенного клиента вместо нее одна строка, B14.11).
    const api = await show(meWith("tilda"), vi.fn().mockResolvedValue({ configured: true, enabled: true, state: "ready", host: "blog.ventprom.example" }), {}, vi.fn().mockResolvedValue(pcStub("connected", "blog")));
    // готовый блог: шаг выполнен, поэтому в карточке запуска его нет (там только то, что осталось), бриф остался
    await waitFor(() => expect(document.querySelector('[data-step="brief"]')).toBeTruthy());
    expect(api.getBlog).toHaveBeenCalled();
    expect(document.querySelector('[data-step="access"]')).toBeNull();
    expect(screen.queryByText("Блог blog.ventprom.example, домен подтвержден")).toBeNull();
  });

  it("блог не подключен: шаг «осталось», а не «нет данных»", async () => {
    await show(meWith("bitrix"));
    await waitFor(() => expect(steps().getByText("Подключите блог: так будут выходить статьи (доступ в сайт не нужен)")).toBeTruthy());
  });

  it("сбой ответа о блоге: «нет данных о состоянии блога», а не «проверяем» и не «не подключен»", async () => {
    await show(meWith("unknown"), vi.fn().mockRejectedValue(new Error("500")), undefined, vi.fn().mockRejectedValue(new Error("500")));
    await waitFor(() => expect(steps().getByText("Нет данных о состоянии блога")).toBeTruthy());
    expect(screen.queryByText("Проверяем состояние блога")).toBeNull();
  });

  it("WordPress: блог не запрашивается", async () => {
    const api = await show(meWith("wordpress"));
    expect(api.getBlog).not.toHaveBeenCalled();
    expect(steps().getByText("Доступ к сайту для публикации")).toBeTruthy();
  });
});
