import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type LeadGoalsList, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { LeadGoalsCard } from "./LeadGoals";

const base: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: { url: "https://example.ru", engine: "wordpress", metrika_counter_id: "777", webmaster_host_id: null, lead_goal_ids: [] },
};
const LIST: LeadGoalsList = {
  counter_id: "777",
  goals: [
    { id: "1", name: "Отправка формы", type: "action", chosen: false },
    { id: "2", name: "Клик по телефону", type: "action", chosen: false },
  ],
  missing: [],
  max: 19,
};

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <LeadGoalsCard /> : null;
}

function show(me: Me, over: Record<string, unknown> = {}) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    listLeadGoals: vi.fn().mockResolvedValue(LIST),
    chooseLeadGoals: vi.fn().mockResolvedValue(me.site),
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
  return api;
}

describe("заявки на сайте: выбор целей Метрики", () => {
  it("без счетчика карточка остается и говорит, что сначала нужен счетчик в «Подключениях»", async () => {
    const api = show({ ...base, site: { ...base.site!, metrika_counter_id: null } });
    await screen.findByRole("heading", { name: "Заявки на сайте" });
    expect(api.listLeadGoals).not.toHaveBeenCalled();
    expect(screen.getByText("Цели не выбраны")).toBeTruthy();
    expect(screen.getByRole("link", { name: "«Подключения»" }).getAttribute("href")).toBe("/connect");
    expect(screen.queryByRole("button", { name: "Выбрать цели" })).toBeNull();
  });

  it("участнику команды без счетчика не предлагает идти в «Подключения»", async () => {
    show({ ...base, membership_role: "member", site: { ...base.site!, metrika_counter_id: null } });
    await screen.findByRole("heading", { name: "Заявки на сайте" });
    expect(screen.getByText(/Счетчик и цели заявок выбирает владелец клиента/)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "«Подключения»" })).toBeNull();
  });

  it("пока ничего не выбрано, пишет «цели не выбраны», а не число; список целей не запрашивается без кнопки", async () => {
    const api = show(base);
    await screen.findByRole("heading", { name: "Заявки на сайте" });
    expect(screen.getByText("Цели не выбраны")).toBeTruthy();
    expect(screen.getByText(/Пока цели не выбраны, число заявок не показываем/)).toBeTruthy();
    expect(api.listLeadGoals).not.toHaveBeenCalled();
  });

  it("владелец отмечает цели и сохраняет: уходит список номеров", async () => {
    const user = userEvent.setup();
    const api = show(base);
    await user.click(await screen.findByRole("button", { name: "Выбрать цели" }));
    await user.click(await screen.findByRole("checkbox", { name: /Отправка формы/ }));
    await user.click(screen.getByRole("button", { name: "Сохранить выбор" }));
    await waitFor(() => expect(api.chooseLeadGoals).toHaveBeenCalledWith("777", ["1"]));
  });

  it("без отметок кнопка «Снять выбор» отправляет пустой список", async () => {
    const user = userEvent.setup();
    const api = show(base);
    await user.click(await screen.findByRole("button", { name: "Выбрать цели" }));
    await user.click(await screen.findByRole("button", { name: "Снять выбор" }));
    await waitFor(() => expect(api.chooseLeadGoals).toHaveBeenCalledWith("777", []));
  });

  it("предел выбора: лишняя цель не отмечается", async () => {
    const user = userEvent.setup();
    show(base, { listLeadGoals: vi.fn().mockResolvedValue({ ...LIST, max: 1 }) });
    await user.click(await screen.findByRole("button", { name: "Выбрать цели" }));
    await user.click(await screen.findByRole("checkbox", { name: /Отправка формы/ }));
    await user.click(screen.getByRole("checkbox", { name: /Клик по телефону/ }));
    expect((screen.getByRole("checkbox", { name: /Клик по телефону/ }) as HTMLInputElement).checked).toBe(false);
  });

  it("цель, которой нет в счетчике, названа предупреждением", async () => {
    const user = userEvent.setup();
    show({ ...base, site: { ...base.site!, lead_goal_ids: ["9"] } }, { listLeadGoals: vi.fn().mockResolvedValue({ ...LIST, missing: ["9"] }) });
    expect(await screen.findByText("Целей отмечено: 1")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Изменить цели" }));
    expect(await screen.findByText(/Цели с номерами 9 в счетчике больше нет/)).toBeTruthy();
  });

  it("ошибка Яндекса показана понятным текстом, выбор не теряется", async () => {
    const user = userEvent.setup();
    show(base, { listLeadGoals: vi.fn().mockRejectedValue(new ApiRequestError("counter_not_selected", 409)) });
    await user.click(await screen.findByRole("button", { name: "Выбрать цели" }));
    expect(await screen.findByText(/Сначала выберите счетчик Метрики/)).toBeTruthy();
  });

  it("цели взял сервер: сказано, что автоматически, и их можно поменять", async () => {
    show({ ...base, site: { ...base.site!, lead_goal_ids: ["1", "2"], lead_goals_state: "auto" } });
    expect(await screen.findByText("Выбрано автоматически: 2")).toBeTruthy();
    expect(screen.getByText(/Эти цели мы взяли сами/)).toBeTruthy();
    expect(screen.queryByText(/Целей отмечено/)).toBeNull();
    expect(screen.getByRole("button", { name: "Изменить цели" })).toBeTruthy();
  });

  it("цели выбрал человек: слова «автоматически» нет", async () => {
    show({ ...base, site: { ...base.site!, lead_goal_ids: ["1"], lead_goals_state: "human" } });
    expect(await screen.findByText("Целей отмечено: 1")).toBeTruthy();
    expect(screen.queryByText(/автоматически|взяли сами/i)).toBeNull();
  });

  it.each([
    ["declined", /Цели сняты вручную/],
    ["no_goals", /В счетчике Метрики нет целей/],
    ["unclear", /ни одна не говорит однозначно/],
  ] as const)("целей нет: причина названа словами (%s)", async (state, text) => {
    show({ ...base, site: { ...base.site!, lead_goals_state: state } });
    expect(await screen.findByText(text)).toBeTruthy();
    expect(screen.getByText("Цели не выбраны")).toBeTruthy();
    expect(screen.queryByText(/Пока цели не выбраны/)).toBeNull();
  });

  it("не владелец видит выбор, но кнопок нет", async () => {
    show({ ...base, membership_role: "member", site: { ...base.site!, lead_goal_ids: ["1"] } });
    expect(await screen.findByText("Целей отмечено: 1")).toBeTruthy();
    expect(screen.getByText(/выбирает только владелец клиента/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Изменить цели" })).toBeNull();
  });
});
