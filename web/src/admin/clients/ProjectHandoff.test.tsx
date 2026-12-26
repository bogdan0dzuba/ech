import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { onProjectChanged } from "../../api/events";
import { ApiRequestError, type Api, type ProjectHandoff as State } from "../../api/types";
import ProjectHandoff, { handoffProblem } from "./ProjectHandoff";

const url = "https://client.example";
const olga = { id: "u1", name: "Ольга", login: "olga" };
const free: State = { reason: null, owner: olga, personal: [], staff: [
  { id: "u2", name: "Анна", login: "anna", problem: null }, { id: "u3", name: "Петр", login: "petr", problem: "project_limit" }] };

function show(state: State | Error, over: Partial<Api> = {}) {
  const api = {
    getProjectHandoff: state instanceof Error ? vi.fn().mockRejectedValue(state) : vi.fn().mockResolvedValue(state),
    handoffProject: vi.fn().mockResolvedValue({ id: "c1", owner_id: "u2" }),
    totpVerify: vi.fn().mockResolvedValue({}),
    ...over,
  };
  const onChanged = vi.fn();
  render(<ApiProvider api={api as unknown as Api}><ProjectHandoff id="c1" url={url} onChanged={onChanged} /></ApiProvider>);
  return { api, onChanged };
}

const click = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));

async function choose() {
  await click("Передать другому сотруднику");
  fireEvent.change(screen.getByLabelText("Кому передать"), { target: { value: "u2" } });
  await click("Проверить и передать");
}

describe("Передача проекта сотруднику", () => {
  it("кабинет клиента и закрытый доступ: действия нет", async () => {
    await act(async () => { show({ reason: "owner_unavailable", owner: null, personal: [], staff: [] }); });
    await act(async () => { show(new ApiRequestError("super_admin_only", 403)); });
    expect(screen.queryByRole("region", { name: "Передача проекта" })).toBeNull();
  });

  it("передает только после подтверждения и перечитывает карточку", async () => {
    const { api, onChanged } = show(free), told = vi.fn(), off = onProjectChanged(told);
    await click("Передать другому сотруднику");
    expect((screen.getByRole("button", { name: "Проверить и передать" }) as HTMLButtonElement).disabled).toBe(true);
    const busyPerson = screen.getByRole("option", { name: /Петр.*предел проектов/ }) as HTMLOptionElement;
    expect(busyPerson.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Кому передать"), { target: { value: "u2" } });
    await click("Проверить и передать");
    expect(screen.getByText(/сразу пропадет из/)).toBeTruthy();
    expect(api.handoffProject).not.toHaveBeenCalled();
    await click("Передать проект");
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(api.handoffProject).toHaveBeenCalledWith("c1", { expected_url: url, from_user_id: "u1", to_user_id: "u2", disconnect: [] });
    await waitFor(() => expect(told).toHaveBeenCalledTimes(1)); // «Ведет» и права строки берутся из данных входа
    off();
    expect(screen.queryByText(/личное подключение/)).toBeNull();
    await waitFor(() => expect(api.getProjectHandoff).toHaveBeenCalledTimes(2));
  });

  it("личное подключение: называет сервис и порядок действий, выбора нет", async () => {
    show({ ...free, reason: "personal_connection", personal: ["yandex", "google"] });
    await click("Передать другому сотруднику");
    expect(screen.getByText(/Яндекс и Google: подключено личным аккаунтом/)).toBeTruthy();
    expect(screen.getByText(/популярные запросы Вебмастера.*При отключении Google/)).toBeTruthy();
    expect(screen.queryByLabelText("Кому передать")).toBeNull();
  });

  it("ушедший сотрудник: называет сервисы, которые отключит передача, и отправляет их список", async () => {
    const { api } = show({ ...free, personal: ["google", "yandex"] });
    await choose();
    expect(screen.getByText(/Google и Яндекс: личное подключение прежнего сотрудника отключится/)).toBeTruthy();
    expect(screen.getByText(/популярные запросы Вебмастера.*чтение статей.*не вернутся/)).toBeTruthy();
    expect(screen.getByText(/При отключении Google его числа сотрутся/)).toBeTruthy();
    expect(screen.queryByText(/числа тоже/)).toBeNull();
    await click("Передать проект");
    await waitFor(() => expect(api.handoffProject).toHaveBeenCalledWith("c1", expect.objectContaining({ disconnect: ["google", "yandex"] })));
  });

  it("старый вход: просит код и не теряет выбор", async () => {
    const handoffProject = vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403));
    show(free, { handoffProject });
    await choose();
    await click("Передать проект");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Передать проект" })).toBeNull());
    expect(screen.getByText(/сразу пропадет из/)).toBeTruthy();
  });

  it("отказ сервера словами и кнопка «Обновить данные»", async () => {
    show(free, { handoffProject: vi.fn().mockRejectedValue(new ApiRequestError("owner_changed", 409)) });
    await choose();
    await click("Передать проект");
    expect(await screen.findByText("Владелец проекта уже изменился.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Обновить данные" })).toBeTruthy();
    expect(handoffProblem("unknown")).toContain("Не удалось подтвердить");
  });
});
