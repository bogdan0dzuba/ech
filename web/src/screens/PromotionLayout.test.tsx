import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me, Project } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Layout from "./Layout";

function show(path: string, promotion: Project["promotion"], role: "owner" | "member" = "owner") {
  let selected = "a";
  const api = {
    selectProject: async (id: string) => { selected = id; },
    me: async (): Promise<Me> => ({
      user: { id: "u", display_name: "Тест", yandex_login: "test", email: null, yandex_linked: true },
      client: { id: selected, name: "Сайт " + selected, slug: selected },
      projects: ["a", "b"].map((id) => ({
        id, name: "Сайт " + id, slug: id, site_url: "https://" + id + ".example", role,
        current: id === selected, promotion: id === "a" ? promotion : "enabled",
      })),
      platform_role: "client", admin_sections: [], membership_role: role, connections: [], site: null,
    }),
  };
  function Ready() {
    const { state, switchProject } = useSession();
    return state.status === "ready" ? (
      <>
        <button onClick={() => void switchProject("b")}>Сменить проект</button>
        <Layout />
      </>
    ) : null;
  }
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}><Ready /></MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}

const cases = [
  ["paused", /Продвижение приостановлено/],
  ["scheduled", /Начало работ запланировано/],
  ["completed", /Продвижение завершено/],
  ["setup", /Продвижение этого сайта пока не подключено/],
  ["awaiting_payment", /Ждем подтверждения оплаты этого сайта/],
] as const;

describe("Уведомление о продвижении в шапке", () => {
  for (const [state, message] of cases) {
    it.each(["/", "/overview", "/overview/", "/Overview", "/%6fverview"])("не повторяет блок обзора %s при " + state, async (path) => {
      show(path, state);
      await screen.findAllByText("Сайт a");
      expect(screen.queryByText(message)).toBeNull();
    });
    it("видно в статьях при " + state, async () => {
      show("/articles", state);
      expect(await screen.findByText(message)).toBeTruthy();
    });
  }

  it("оставляет срок завершения на обзоре", async () => {
    show("/overview/", "finishing");
    expect(await screen.findByText(/Срок продвижения завершен/)).toBeTruthy();
  });

  it("участник не видит просьбу об оплате", async () => {
    show("/articles", "awaiting_payment", "member");
    await screen.findAllByText("Сайт a");
    expect(screen.queryByText(/Ждем подтверждения оплаты/)).toBeNull();
  });

  it("участник видит паузу только до перехода на активный сайт", async () => {
    show("/articles", "paused", "member");
    expect(await screen.findByText(/Продвижение приостановлено/)).toBeTruthy();
    await userEvent.click(screen.getByText("Сменить проект"));
    await screen.findAllByText("Сайт b");
    expect(screen.queryByText(/Продвижение приостановлено/)).toBeNull();
  });
});
