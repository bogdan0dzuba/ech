import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { ApiRequestError, type Api, type DomainMoveTarget } from "../../api/types";
import DomainMove from "./DomainMove";

const url = "https://old.example";
const target = { id: "new", url: "https://next.example" };
const action = { expected_url: url, project_id: target.id, url: target.url, confirmed: true };

function show(over: Partial<Api> = {}) {
  const api = {
    getDomainMove: vi.fn().mockResolvedValue({ available: true, pending: null }),
    prepareDomainMove: vi.fn().mockResolvedValue(target),
    activateDomainMove: vi.fn().mockResolvedValue(target),
    cancelDomainMove: vi.fn().mockResolvedValue(target),
    totpVerify: vi.fn().mockResolvedValue({}),
    ...over,
  };
  const card = (id: string, address: string) => (
    <ApiProvider api={api as unknown as Api}><DomainMove id={id} url={address} /></ApiProvider>
  );
  const view = render(card("old", url));
  return { api, switchTo: (id: string, address: string) => view.rerender(card(id, address)) };
}

async function click(name: string) {
  fireEvent.click(await screen.findByRole("button", { name }));
}

function fill(value: string) {
  fireEvent.change(screen.getByLabelText("Новый домен"), { target: { value } });
  fireEvent.change(screen.getByLabelText("Причина перехода"), { target: { value: "relocation" } });
}

describe("Переход на другой домен", () => {
  it.each([403, 404, 0])("скрывает недоступное действие, ответ %s", async (status) => {
    const getDomainMove = status ? vi.fn().mockRejectedValue(new ApiRequestError("not_found", status))
      : vi.fn().mockResolvedValue({ available: false, pending: null });
    await act(async () => { show({ getDomainMove }); });
    expect(getDomainMove).toHaveBeenCalledWith("old");
    expect(screen.queryByRole("region", { name: "Переход на другой домен" })).toBeNull();
  });

  it("свернут при открытии и принимает только другой домен без пути и параметров", async () => {
    const { api } = show();
    const opener = await screen.findByRole("button", { name: "Сменить домен" });
    expect(opener.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByLabelText("Новый домен")).toBeNull();
    fireEvent.click(opener);
    expect(screen.getByText(/не останавливаются автоматически/)).toBeTruthy();
    const prepare = screen.getByRole("button", { name: "Подготовить карточку" }) as HTMLButtonElement;
    for (const bad of ["www.OLD.example", "next.example/path", "next.example?q=1", "name@next.example",
      "next.example:8000", "127.0.0.1", "https://next.example"]) {
      fill(bad);
      expect(prepare.disabled).toBe(true);
    }
    fill("blog.old.example");
    expect(prepare.disabled).toBe(false);
    expect(api.prepareDomainMove).not.toHaveBeenCalled();
  });

  it("создает отдельную карточку, затем выдает доступ только после подтверждения и проверки оплаты", async () => {
    const activate = vi.fn().mockRejectedValueOnce(new ApiRequestError("payment_required", 409)).mockResolvedValue(target);
    const { api } = show({ activateDomainMove: activate });
    await click("Сменить домен");
    fill("Next.Example");
    await click("Подготовить карточку");
    expect(api.prepareDomainMove).not.toHaveBeenCalled();
    expect(screen.getByText(target.url)).toBeTruthy();
    await click("Подтвердить создание");
    const tariff = await screen.findByRole("link", { name: "Назначьте тариф в новой карточке" });
    expect(tariff.getAttribute("href")).toBe("/admin/clients/new");
    expect(screen.getByRole("link", { name: "Запишите фактическую оплату" }).getAttribute("href")).toBe("/admin/finance/payments/new");
    expect(api.prepareDomainMove).toHaveBeenCalledWith("old", {
      expected_url: url, url: target.url, reason: "relocation", confirmed: true,
    });
    await click("Выдать доступ");
    expect(activate).not.toHaveBeenCalled();
    await click("Подтвердить выдачу доступа");
    expect(await screen.findByText(/Доступ не выдан. Проверьте платный тариф/)).toBeTruthy();
    expect(activate).toHaveBeenCalledWith("old", action);
    await click("Выдать доступ");
    await click("Подтвердить выдачу доступа");
    expect(await screen.findByText(/Владельцу выдан доступ/)).toBeTruthy();
    expect(activate).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("Выдать доступ")).toBeNull();
  });

  it("при измененной карточке позволяет только отменить подготовку, сохраняя данные", async () => {
    const unchangedId = { ...target, url: "" };
    const { api } = show({
      getDomainMove: vi.fn().mockResolvedValue({ available: false, pending: unchangedId }),
      cancelDomainMove: vi.fn().mockResolvedValue(unchangedId),
    });
    await click("Проверить переход");
    expect(screen.getByText(/Карточка изменена/)).toBeTruthy();
    expect(screen.queryByText("Выдать доступ")).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();
    await click("Отменить подготовку");
    expect(api.cancelDomainMove).not.toHaveBeenCalled();
    await click("Подтвердить отмену");
    expect(await screen.findByText(/Карточка, договор и записи об оплатах сохранены/)).toBeTruthy();
    expect(api.cancelDomainMove).toHaveBeenCalledWith("old", { ...action, url: "" });
    expect(api.activateDomainMove).not.toHaveBeenCalled();
  });

  it("после свежего входа оставляет отдельное подтверждение и не повторяет запрос сам", async () => {
    const prepare = vi.fn().mockRejectedValueOnce(new ApiRequestError("reauth_required", 403)).mockResolvedValue(target);
    const { api } = show({ prepareDomainMove: prepare });
    await click("Сменить домен");
    fill("next.example");
    await click("Подготовить карточку");
    await click("Подтвердить создание");
    fireEvent.change(await screen.findByLabelText("Код из приложения"), { target: { value: "123456" } });
    await click("Подтвердить");
    await screen.findByRole("button", { name: "Подтвердить создание" });
    expect(api.totpVerify).toHaveBeenCalledWith("123456");
    expect(prepare).toHaveBeenCalledTimes(1);
    await click("Подтвердить создание");
    await screen.findByText("Выдать доступ");
    expect(prepare).toHaveBeenCalledTimes(2);
  });

  it("сбрасывает подтверждение и игнорирует запоздалый ответ при смене карточки", async () => {
    let finish!: (value: DomainMoveTarget) => void;
    const prepare = vi.fn(() => new Promise<DomainMoveTarget>((resolve) => { finish = resolve; }));
    const { api, switchTo } = show({ prepareDomainMove: prepare });
    await click("Сменить домен");
    fill("next.example");
    await click("Подготовить карточку");
    await click("Подтвердить создание");
    switchTo("other", "https://other.example");
    await click("Сменить домен");
    await act(async () => { finish(target); });
    expect((screen.getByLabelText("Новый домен") as HTMLInputElement).value).toBe("");
    expect(screen.queryByText("Выдать доступ")).toBeNull();
    expect(api.getDomainMove).toHaveBeenLastCalledWith("other");
    fill("next.example");
    await click("Подготовить карточку");
    switchTo("other", "https://changed.example");
    await waitFor(() => expect(screen.queryByText("Подтвердить создание")).toBeNull());
    expect(prepare).toHaveBeenCalledTimes(1);
  });

  it("при подготовке в другой вкладке перечитывает состояние перед следующим действием", async () => {
    const load = vi.fn().mockResolvedValueOnce({ available: true, pending: null }).mockResolvedValue({ available: true, pending: target });
    const prepare = vi.fn().mockRejectedValue(new ApiRequestError("domain_move_pending", 409));
    show({ getDomainMove: load, prepareDomainMove: prepare });
    await click("Сменить домен");
    fill("next.example");
    await click("Подготовить карточку");
    await click("Подтвердить создание");
    await click("Обновить данные");
    await click("Проверить переход");
    expect(screen.getByText("Выдать доступ")).toBeTruthy();
    expect(prepare).toHaveBeenCalledTimes(1);
  });

  it("показывает латинскую запись кириллического домена и предупреждает об изменении карточки", async () => {
    show();
    await click("Сменить домен");
    fill("пример.рф");
    await click("Подготовить карточку");
    expect(screen.getByText("https://пример.рф")).toBeTruthy();
    expect(screen.getByText(/xn--e1afmkfd.xn--p1ai/)).toBeTruthy();
    expect(screen.getByText(/не меняйте название и короткий адрес/i)).toBeTruthy();
  });

  it("объясняет приостановку новой карточки отдельно от оплаты", async () => {
    show({
      getDomainMove: vi.fn().mockResolvedValue({ available: true, pending: target }),
      activateDomainMove: vi.fn().mockRejectedValue(new ApiRequestError("service_hold", 409)),
    });
    await click("Проверить переход");
    await click("Выдать доступ");
    await click("Подтвердить выдачу доступа");
    expect(await screen.findByText(/Работы по новой карточке приостановлены/)).toBeTruthy();
    expect(screen.queryByText(/Проверьте платный тариф/)).toBeNull();
  });

  it("передает выбранную причину отмены и обновляет состояние после отмены", async () => {
    const load = vi.fn().mockResolvedValueOnce({ available: true, pending: target })
      .mockResolvedValue({ available: true, pending: null });
    const { api } = show({ getDomainMove: load });
    await click("Проверить переход");
    await click("Отменить подготовку");
    fireEvent.change(screen.getByLabelText("Причина отмены (необязательно)"), { target: { value: "duplicate" } });
    await click("Подтвердить отмену");
    expect(api.cancelDomainMove).toHaveBeenCalledWith("old", { ...action, cancel_reason: "duplicate" });
    await click("Обновить данные");
    await click("Сменить домен");
    expect(screen.queryByText(/Подготовка отменена/)).toBeNull();
    expect(screen.getByLabelText("Новый домен")).toBeTruthy();
  });

  it("при исчезновении источника не сообщает об успешной отмене", async () => {
    show({
      getDomainMove: vi.fn().mockResolvedValue({ available: false, pending: target }),
      cancelDomainMove: vi.fn().mockRejectedValue(new ApiRequestError("not_found", 404)),
    });
    await click("Проверить переход");
    await click("Отменить подготовку");
    await click("Подтвердить отмену");
    expect(await screen.findByText(/Отмена или выдача не подтверждена/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Открыть подготовленную карточку" }).getAttribute("href")).toBe("/admin/clients/new");
    expect(screen.queryByText(/Подготовка отменена/)).toBeNull();
  });

  it("при удаленном источнике позволяет отменить без адреса старого сайта", async () => {
    const { api, switchTo } = show({ getDomainMove: vi.fn().mockResolvedValue({ available: false, pending: target }) });
    switchTo("old", "");
    await click("Проверить переход");
    expect(screen.getByText(/Исходный сайт отсутствует/)).toBeTruthy();
    await click("Отменить подготовку");
    await click("Подтвердить отмену");
    await screen.findByText(/Подготовка отменена/);
    expect(api.cancelDomainMove).toHaveBeenCalledWith("old", { ...action, expected_url: "" });
  });

  it("показывает адрес сервера и точную латинскую запись подготовленного домена", async () => {
    const pending = { id: "new", url: "https://xn--e1afmkfd.xn--p1ai", display_url: "https://пример.рф" };
    show({ getDomainMove: vi.fn().mockResolvedValue({ available: true, pending }) });
    await click("Проверить переход");
    expect(screen.getAllByText(/https:\/\/пример\.рф/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/https:\/\/xn--e1afmkfd\.xn--p1ai/).length).toBeGreaterThan(0);
  });
});
