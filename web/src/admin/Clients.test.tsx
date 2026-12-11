import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeAdminClients } from "../api/client";
import { ApiRequestError, type Api } from "../api/types";
import Clients from "./Clients";

const item = (id: string, over = {}) => ({ id, name: `Клиент ${id}`, site_url: "https://a.ru", created_at: "2026-12-01T00:00:00Z", last_login_at: null, yandex: null, ...over });
const open = (listClients: ReturnType<typeof vi.fn>) =>
  render(
    <ApiProvider api={{ listClients } as unknown as Api}>
      <Clients />
    </ApiProvider>,
  );

describe("Клиенты (админка)", () => {
  it("нет входа и подключения: «не входил» и «Нет подключения», а не даты и статусы", async () => {
    open(vi.fn().mockResolvedValue({ total: 1, with_site: 1, yandex_connected: 0, items: [item("1")] }));
    expect(await screen.findByText("не входил")).toBeTruthy();
    expect(screen.getByText("Нет подключения")).toBeTruthy();
    expect(screen.getByText(/Данных об оплате нет/)).toBeTruthy();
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
      <ApiProvider api={{ listClients: vi.fn().mockResolvedValue({ total: 1, with_site: 1, yandex_connected: 0, items: [item("7")] }), startSupport } as unknown as Api}>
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
      <ApiProvider api={{ listClients: vi.fn().mockResolvedValue({ total: 1, with_site: 1, yandex_connected: 0, items: [item("7")] }), startSupport } as unknown as Api}>
        <Clients />
      </ApiProvider>,
    );
    fireEvent.click(await screen.findByText("Войти как поддержка"));
    fireEvent.change(screen.getByLabelText(/Причина входа/), { target: { value: "причина" } });
    fireEvent.click(screen.getByRole("button", { name: "Войти" }));
    expect(await screen.findByText(/нужен вход не позже 10 минут назад/)).toBeTruthy();
    expect(assign).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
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
