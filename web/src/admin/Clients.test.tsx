import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeAdminClients } from "../api/client";
import { ApiRequestError, type Api } from "../api/types";
import Clients from "./Clients";

const item = (id: string, over = {}) => ({ id, name: `Клиент ${id}`, slug: `c-0000000${id}`, slug_locked: null, site_url: "https://a.ru", created_at: "2026-12-01T00:00:00Z", last_login_at: null, yandex: null, publishing_paused: null, baseline: { state: "sealed", waiting: 0 }, ...over });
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

  it("разбор ответа: slug, причина запрета и право переименования", () => {
    const r = normalizeAdminClients({ total: 1, can_rename_slug: true, items: [item("1", { slug: "lida", slug_locked: "slug_has_articles" })] });
    expect(r.can_rename_slug).toBe(true);
    expect(r.items[0].slug).toBe("lida");
    expect(r.items[0].slug_locked).toBe("slug_has_articles");
    const bare = normalizeAdminClients({ total: 1, can_rename_slug: "yes", items: [item("1")] });
    expect(bare.can_rename_slug).toBe(false); // только настоящее true
    expect(bare.items[0].slug_locked).toBeNull();
  });

  const withSlug = (listClients: ReturnType<typeof vi.fn>, rename?: ReturnType<typeof vi.fn>) =>
    render(
      <ApiProvider api={{ ...noDeletions, listClients, renameClientSlug: rename } as unknown as Api}>
        <Clients />
      </ApiProvider>,
    );
  const page = (items: unknown[], can = true) => ({ total: items.length, with_site: 0, yandex_connected: 0, can_rename_slug: can, items });

  it("slug виден всем, у кого открыт раздел; кнопки переименования у обычного админа нет", async () => {
    withSlug(vi.fn().mockResolvedValue(page([item("1", { slug: "lida" })], false)));
    expect(await screen.findByText("lida")).toBeTruthy();
    expect(screen.queryByText("Переименовать")).toBeNull();
  });

  it("суперадмин переименовывает: проверка формы, отправка, обновление списка", async () => {
    const rename = vi.fn().mockResolvedValue({ slug: "lida", previous: "c-00000001" });
    const list = vi.fn().mockResolvedValue(page([item("1")]));
    withSlug(list, rename);
    fireEvent.click(await screen.findByText("Переименовать"));
    const save = screen.getByRole("button", { name: "Сохранить" }) as HTMLButtonElement;
    fireEvent.change(screen.getByLabelText("Новый slug"), { target: { value: "Лида" } });
    expect(save.disabled).toBe(true);
    expect(screen.getByRole("alert").textContent).toMatch(/От 3 до 32 знаков/);
    fireEvent.change(screen.getByLabelText("Новый slug"), { target: { value: "c-00000001" } });
    expect(save.disabled).toBe(true); // то же имя
    fireEvent.change(screen.getByLabelText("Новый slug"), { target: { value: "lida" } });
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    await vi.waitFor(() => expect(rename).toHaveBeenCalledWith("1", "lida"));
    await vi.waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  });

  it("привязанный клиент: вместо кнопки причина словами, запрос не уходит", async () => {
    const rename = vi.fn();
    withSlug(vi.fn().mockResolvedValue(page([item("1", { slug_locked: "slug_has_articles" }), item("2", { slug: "echo-ai", slug_locked: "slug_public_repo" })])), rename);
    expect(await screen.findByText(/уже есть статьи/)).toBeTruthy();
    expect(screen.getByText(/лежит в публичном репозитории/)).toBeTruthy();
    expect(screen.queryByText("Переименовать")).toBeNull();
    expect(rename).not.toHaveBeenCalled();
  });

  it("отказ сервера показан словами, поле остается; отмена возвращает slug", async () => {
    const rename = vi.fn().mockRejectedValue(new ApiRequestError("slug_taken", 409));
    withSlug(vi.fn().mockResolvedValue(page([item("1")])), rename);
    fireEvent.click(await screen.findByText("Переименовать"));
    fireEvent.change(screen.getByLabelText("Новый slug"), { target: { value: "lida" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    expect(await screen.findByText("Такое имя уже занято другим клиентом.")).toBeTruthy();
    expect((screen.getByLabelText("Новый slug") as HTMLInputElement).value).toBe("lida");
    fireEvent.click(screen.getByRole("button", { name: "Отмена" }));
    expect(screen.getByText("c-00000001")).toBeTruthy();
  });

  it("нужен свежий вход: вместо ошибки поле кода", async () => {
    const rename = vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403));
    withSlug(vi.fn().mockResolvedValue(page([item("1")])), rename);
    fireEvent.click(await screen.findByText("Переименовать"));
    fireEvent.change(screen.getByLabelText("Новый slug"), { target: { value: "lida" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    expect(await screen.findByLabelText("Код из приложения")).toBeTruthy();
  });
});
