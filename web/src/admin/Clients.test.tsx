import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeAdminClients } from "../api/client";
import { ApiRequestError, type Api } from "../api/types";
import Clients from "./Clients";

const item = (id: string, over = {}) => ({ id, name: `Клиент ${id}`, site_url: "https://a.ru", created_at: "2026-12-01T00:00:00Z", last_login_at: null, yandex: null, publishing_paused: null, ...over });
// блок «Заявки на удаление данных» (Issue #195) живет в той же странице: пустой список, чтобы не мешать остальным проверкам
const noDeletions = {
  listDeletionRequests: vi.fn().mockResolvedValue({ counts: { new: 0, approved: 0, done: 0, declined: 0, withdrawn: 0 }, response_working_days: 10, can_decide: false, items: [] }),
};
const open = (listClients: ReturnType<typeof vi.fn>) =>
  render(
    <ApiProvider api={{ ...noDeletions, listClients } as unknown as Api}>
      <Clients />
    </ApiProvider>,
  );

describe("Клиенты (админка)", () => {
  it("нет входа и подключения: «не входил» и «Нет подключения», а не даты и статусы", async () => {
    open(vi.fn().mockResolvedValue({ total: 1, with_site: 1, yandex_connected: 0, items: [item("1")] }));
    expect(await screen.findByText("не входил")).toBeTruthy();
    expect(screen.getByText("Нет подключения")).toBeTruthy();
    expect(screen.getByText(/Оплаты клиентов/)).toBeTruthy();
  });

  it("пустой список: «Нет данных»", async () => {
    open(vi.fn().mockResolvedValue({ total: 0, with_site: 0, yandex_connected: 0, items: [] }));
    expect(await screen.findByText("Нет данных")).toBeTruthy();
  });

  it("листает страницы по 100", async () => {
    const list = vi.fn().mockResolvedValue({ total: 150, with_site: 0, yandex_connected: 0, items: [item("1")] });
    open(list);
    fireEvent.click(await screen.findByText("Дальше"));
    await screen.findByText("Клиент 1");
    expect(list).toHaveBeenLastCalledWith(100);
  });

  it("«Войти как поддержка» открывает кабинет клиента; отказ показывается", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    const startSupport = vi.fn().mockResolvedValueOnce(undefined);
    render(
      <ApiProvider api={{ ...noDeletions, listClients: vi.fn().mockResolvedValue({ total: 1, with_site: 1, yandex_connected: 0, items: [item("7")] }), startSupport } as unknown as Api}>
        <Clients />
      </ApiProvider>,
    );
    fireEvent.click(await screen.findByText("Войти как поддержка"));
    const go = screen.getByRole("button", { name: "Войти" }) as HTMLButtonElement;
    expect(go.disabled).toBe(true); // без причины вход закрыт
    fireEvent.change(screen.getByLabelText(/Причина входа/), { target: { value: "Вопрос по оплате" } });
    fireEvent.click(screen.getByRole("button", { name: "Войти" }));
    await vi.waitFor(() => expect(assign).toHaveBeenCalledWith("/"));
    expect(startSupport).toHaveBeenCalledWith("7", "Вопрос по оплате");
    vi.unstubAllGlobals();
  });

  it("отказ входа в поддержку показан текстом, переход не выполняется", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    const startSupport = vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403));
    render(
      <ApiProvider api={{ ...noDeletions, listClients: vi.fn().mockResolvedValue({ total: 1, with_site: 1, yandex_connected: 0, items: [item("7")] }), startSupport } as unknown as Api}>
        <Clients />
      </ApiProvider>,
    );
    fireEvent.click(await screen.findByText("Войти как поддержка"));
    fireEvent.change(screen.getByLabelText(/Причина входа/), { target: { value: "причина" } });
    fireEvent.click(screen.getByRole("button", { name: "Войти" }));
    expect(await screen.findByText("Для входа в режим поддержки подтвердите вход кодом из приложения.")).toBeTruthy();
    expect(screen.getByLabelText("Код из приложения")).toBeTruthy();
    expect(assign).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  });

  it("пауза публикаций: нужна причина, затем отправка и обновление списка", async () => {
    const pause = vi.fn().mockResolvedValue(undefined);
    const list = vi.fn().mockResolvedValue({ total: 1, with_site: 1, yandex_connected: 0, items: [item("7")] });
    render(
      <ApiProvider api={{ ...noDeletions, listClients: list, pauseClientPublishing: pause } as unknown as Api}>
        <Clients />
      </ApiProvider>,
    );
    fireEvent.click(await screen.findByText("Поставить на паузу"));
    expect((screen.getByRole("button", { name: "Поставить" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText(/Причина паузы/), { target: { value: "Проверка оплаты" } });
    fireEvent.click(screen.getByRole("button", { name: "Поставить" }));
    await vi.waitFor(() => expect(pause).toHaveBeenCalledWith("7", "Проверка оплаты"));
    await vi.waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  });

  it("клиент на паузе: причина, кто поставил и снятие", async () => {
    const resume = vi.fn().mockResolvedValue(undefined);
    const paused = { at: "2026-12-10T10:00:00Z", reason: "ремонт сайта", by: "client" };
    render(
      <ApiProvider api={{ ...noDeletions, listClients: vi.fn().mockResolvedValue({ total: 1, with_site: 1, yandex_connected: 0, items: [item("7", { publishing_paused: paused })] }), resumeClientPublishing: resume } as unknown as Api}>
        <Clients />
      </ApiProvider>,
    );
    expect(await screen.findByText(/На паузе \(клиент\)/)).toBeTruthy();
    expect(screen.getByText("ремонт сайта")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Снять паузу" }));
    await vi.waitFor(() => expect(resume).toHaveBeenCalledWith("7"));
  });

  it("закрытый раздел и сбой", async () => {
    open(vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)));
    expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
  });

  it("разбор ответа: неизвестное подключение = null", () => {
    const r = normalizeAdminClients({ total: "x", items: [{ ...item("1"), yandex: "weird", email: "a@b" }] });
    expect(r.total).toBe(0);
    expect(r.items[0].yandex).toBeNull();
    expect("email" in r.items[0]).toBe(false);
  });
});
