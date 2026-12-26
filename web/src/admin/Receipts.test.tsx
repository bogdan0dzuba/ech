import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me } from "../api/types";
import { RequireAuth, SessionProvider } from "../auth/session";
import AdminApp from "./AdminApp";
import Receipts from "./Receipts";
import type { ReceiptItem, ReceiptQueue } from "./receiptTypes";

const me = (sections: string[], role: Me["platform_role"] = "admin"): Me => ({
  user: { id: "u", display_name: "Менеджер", yandex_login: "v", email: null, yandex_linked: true }, client: { id: "c", name: "К", slug: "k" },
  platform_role: role, membership_role: "owner", admin_sections: sections, connections: [], site: null,
});
const item = (id: string, over: Partial<ReceiptItem> = {}): ReceiptItem => ({ id, day: "2026-12-18", amount_minor: 3_600_000, currency: "RUB", payer: `Плательщик ${id}`, purpose: "По счету 104", suggestion: null, ...over });
const queue = (over: Partial<ReceiptQueue> = {}): ReceiptQueue => ({
  account: "ECHO AI, …4821", today: "2026-12-19", total: 2, read_at: "2026-12-19T09:00:00+00:00", read_failed: false, items: [item("a", { suggestion: { client_id: "c1", by: "site" } }), item("b")],
  clients: [
    { id: "c1", name: "Вент", site_url: "https://www.vent.example/", next_from: "2026-12-01", awaits_first_article: false },
    { id: "c2", name: "Сад", site_url: null, next_from: "2027-01-31", awaits_first_article: true },
  ], ...over,
});
const done = { id: "a", client_name: "Вент", period_from: "2026-12-01", period_to: "2026-12-31" };

async function open(who: Me, over: Partial<Api> = {}, path = "/admin/finance/receipts") {
  const api = {
    me: vi.fn().mockResolvedValue(who), getReceipts: vi.fn().mockResolvedValue(queue()), assignReceipt: vi.fn().mockResolvedValue(done), undoReceipt: vi.fn().mockResolvedValue({ id: "a" }), ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}><SessionProvider>
      <MemoryRouter initialEntries={[path]}><Routes><Route element={<RequireAuth />}><Route path="/admin/*" element={<AdminApp />} /></Route></Routes></MemoryRouter>
    </SessionProvider></ApiProvider>,
  );
  await vi.waitFor(() => expect(document.querySelector('[aria-busy="true"]')).toBeNull());
  return api;
}
const start = async (id: string) => userEvent.click(await screen.findByRole("button", { name: new RegExp(`Указать клиента: Плательщик ${id}`) }));
const submit = () => screen.getByRole("button", { name: "Привязать и отметить оплату" }) as HTMLButtonElement;

describe("Поступления без клиента", () => {
  it("первый экран сотрудника: подсказка подставлена, период и клиент уходят одной записью, очередь перечитана", async () => {
    const api = await open(me(["receipts"]), {}, "/admin");
    expect(await screen.findByRole("heading", { level: 1, name: "Поступления без клиента" })).toBeTruthy();
    expect(screen.queryByText("Уже привязаны")).toBeNull();
    await start("a");
    expect((screen.getByLabelText("Клиент") as HTMLSelectElement).value).toBe("c1");
    expect(screen.getByText("Адрес vent.example указан в назначении платежа.")).toBeTruthy();
    expect((screen.getByLabelText("По") as HTMLInputElement).value).toBe("2026-12-31");
    await userEvent.click(screen.getByRole("button", { name: "3 мес." }));
    await userEvent.click(submit());
    expect(api.assignReceipt).toHaveBeenCalledWith("a", { client_id: "c1", period_from: "2026-12-01", period_to: "2027-02-28" });
    expect(await screen.findByText("Оплата отмечена: Вент, 01.12.2026 – 31.12.2026.")).toBeTruthy();
    expect(api.getReceipts).toHaveBeenCalledTimes(2);
  });

  it("без подсказки клиент не выбран; до первой статьи спрашиваем месяцы, а не даты", async () => {
    const api = await open(me(["receipts"]));
    await start("b");
    expect(submit().disabled).toBe(true);
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c2");
    expect(screen.queryByLabelText("Оплачено с")).toBeNull();
    const months = screen.getByLabelText("Оплачено месяцев");
    for (const wrong of ["0", "37", "x"]) {
      await userEvent.clear(months);
      await userEvent.type(months, wrong);
      expect(submit().disabled).toBe(true);
    }
    await userEvent.clear(months);
    await userEvent.type(months, "2");
    await userEvent.click(submit());
    expect(api.assignReceipt).toHaveBeenCalledWith("b", { client_id: "c2", period_from: "2027-01-31", period_to: "2027-03-30" });
  });

  it("занятый период: даты названы, без нового периода не отправить", async () => {
    const overlaps = [{ period_from: "2026-12-15", period_to: "2027-01-14", same_money: false }];
    const api = await open(me(["receipts"]), { assignReceipt: vi.fn().mockRejectedValue(new ApiRequestError("period_overlap", 409, { overlaps })) });
    await start("a");
    await userEvent.click(submit());
    expect(await screen.findByText(/Уже оплачено: 15\.12\.2026 – 14\.01\.2027/)).toBeTruthy();
    expect(submit().disabled).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "1 мес." }));
    expect(submit().disabled).toBe(false);
    expect(api.assignReceipt).toHaveBeenCalledTimes(1);
  });

  it("показана часть очереди: сказано, сколько всего", async () => {
    await open(me(["receipts"]), { getReceipts: vi.fn().mockResolvedValue(queue({ total: 350 })) });
    expect(screen.getByText(/Показаны последние \d+ из 350/)).toBeTruthy();
  });

  it("та же оплата внесена вручную: связывается с ее датами", async () => {
    const overlaps = [{ period_from: "2026-12-05", period_to: "2027-01-04", same_money: true }];
    const assign = vi.fn().mockRejectedValueOnce(new ApiRequestError("period_overlap", 409, { overlaps })).mockResolvedValue(done);
    await open(me(["receipts"]), { assignReceipt: assign });
    await start("a");
    await userEvent.click(submit());
    await userEvent.click(await screen.findByRole("button", { name: "Это та же оплата, связать" }));
    expect(assign).toHaveBeenLastCalledWith("a", { client_id: "c1", period_from: "2026-12-05", period_to: "2027-01-04" });
  });

  it("такую же сумму внесли вручную за другой период: связать или явно отметить отдельно", async () => {
    const overlaps = [{ period_from: "2026-11-01", period_to: "2026-11-30", same_money: true }];
    const assign = vi.fn().mockRejectedValueOnce(new ApiRequestError("same_money_entered", 409, { overlaps })).mockResolvedValue(done);
    await open(me(["receipts"]), { assignReceipt: assign });
    await start("a");
    await userEvent.click(submit());
    expect(await screen.findByRole("button", { name: "Это та же оплата, связать" })).toBeTruthy();
    expect(submit().disabled).toBe(true);
    await userEvent.click(screen.getByRole("checkbox", { name: /Это другой платеж/ }));
    // подтверждали для одного клиента: у другого спрашиваем заново
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c2");
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c1");
    expect(screen.queryByRole("checkbox", { name: /Это другой платеж/ })).toBeNull();
    assign.mockRejectedValueOnce(new ApiRequestError("same_money_entered", 409, { overlaps }));
    await userEvent.click(submit());
    await userEvent.click(await screen.findByRole("checkbox", { name: /Это другой платеж/ }));
    await userEvent.click(submit());
    expect(assign).toHaveBeenLastCalledWith("a", { client_id: "c1", period_from: "2026-12-01", period_to: "2026-12-31", confirm_other_payment: true });
  });

  it("платеж уже разобрали, а повтор не загрузился: сказано и то и другое, список перечитан", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValueOnce(queue({ total: 0, items: [] }));
    await open(me(["receipts"]), { getReceipts: get, assignReceipt: vi.fn().mockRejectedValue(new ApiRequestError("receipt_not_open", 409)) });
    await start("a");
    await userEvent.click(submit());
    expect(await screen.findByText(/Этот платеж уже привязан или размечен/)).toBeTruthy();
    expect(await screen.findByText("Все поступления привязаны к клиентам.")).toBeTruthy();
  });

  it("оплата отмечена, а список не перечитался: про оплату все равно сказано", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockRejectedValue(new Error("сеть"));
    await open(me(["receipts"]), { getReceipts: get });
    await start("a");
    await userEvent.click(submit());
    expect(await screen.findByText("Не удалось загрузить поступления")).toBeTruthy();
    expect(screen.getByText(/Оплата отмечена: Вент/)).toBeTruthy();
  });

  it("до первой статьи период занят: дат на экране нет, поэтому предлагаем обновить список", async () => {
    const overlaps = [{ period_from: "2027-01-31", period_to: "2027-02-27", same_money: false }];
    const api = await open(me(["receipts"]), { assignReceipt: vi.fn().mockRejectedValue(new ApiRequestError("period_overlap", 409, { overlaps })) });
    await start("b");
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c2");
    await userEvent.click(submit());
    await userEvent.click(await screen.findByRole("button", { name: "Обновить список" }));
    expect(api.getReceipts).toHaveBeenCalledTimes(2);
    expect(screen.queryByLabelText("Клиент")).toBeNull();
  });

  it("такая же сумма на другом сайте владельца: только после подтверждения", async () => {
    const assign = vi.fn().mockRejectedValueOnce(new ApiRequestError("similar_project_payment", 409)).mockResolvedValue(done);
    await open(me(["receipts"]), { assignReceipt: assign });
    await start("a");
    await userEvent.click(submit());
    const box = await screen.findByRole("checkbox", { name: "Это отдельный платеж" });
    expect(submit().disabled).toBe(true);
    await userEvent.click(box);
    await userEvent.click(submit());
    expect(assign).toHaveBeenLastCalledWith("a", expect.objectContaining({ confirm_other_project: true }));
  });

  it("сумма не сходится с тарифом: предупреждение только у того, кто видит цены", async () => {
    const priced = queue();
    priced.clients[0].price_minor = 3_600_000;
    await open(me(["receipts", "service_packages"]), { getReceipts: vi.fn().mockResolvedValue(priced) });
    await start("a");
    expect(screen.queryByText(/По тарифу за этот период/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "12 мес." }));
    expect(screen.getByText(/По тарифу за этот период 432\s000/)).toBeTruthy();
    expect(submit().disabled).toBe(false);
  });

  it("владелец отменяет привязку в два шага", async () => {
    const recent = [{ ...done, day: "2026-12-18", amount_minor: 3_600_000, currency: "RUB" }];
    const api = await open(me([], "super_admin"), { getReceipts: vi.fn().mockResolvedValue(queue({ recent })) });
    await userEvent.click(screen.getByRole("button", { name: /Отменить привязку: Вент/ }));
    expect(api.undoReceipt).not.toHaveBeenCalled();
    const row = screen.getByText(/Отметка об оплате снимется/).parentElement!;
    await userEvent.click(within(row).getByRole("button", { name: "Отменить привязку" }));
    expect(api.undoReceipt).toHaveBeenCalledWith("a");
    expect(await screen.findByText("Привязка отменена, платеж вернулся в очередь.")).toBeTruthy();
  });

  it("счет не выбран, раздел закрыт и пустая очередь названы по-разному", async () => {
    await open(me(["receipts"]), { getReceipts: vi.fn().mockRejectedValue(new ApiRequestError("account_not_chosen", 409)) });
    expect(screen.getByText("Счет Echo AI не выбран")).toBeTruthy();
    const closed = await open(me(["tariffs"]));
    expect(closed.getReceipts).not.toHaveBeenCalled();
    await open(me(["receipts"]), { getReceipts: vi.fn().mockResolvedValue(queue({ total: 0, items: [], clients: [] })) });
    expect(screen.getByText("Все поступления привязаны к клиентам.")).toBeTruthy();
  });

  it("выписка не прочитана: пустая очередь не выдается за «все привязано»", async () => {
    await open(me(["receipts"]), { getReceipts: vi.fn().mockResolvedValue(queue({ total: 0, items: [], read_at: null, read_failed: true })) });
    expect(screen.getByText(/Выписка по счету еще не прочитана/)).toBeTruthy();
    expect(screen.getByText(/Последнее чтение выписки не удалось/)).toBeTruthy();
    expect(screen.queryByText("Все поступления привязаны к клиентам.")).toBeNull();
  });

  it("над списком «Оплат»: первые три, счет всех, привязка перечитывает и список оплат", async () => {
    const list = vi.fn().mockResolvedValue({ total: 0, items: [], commerce: null });
    const four = queue({ total: 9, items: ["a", "b", "d", "e"].map((id) => item(id)), recent: [{ ...done, id: "z", day: "2026-12-01", amount_minor: 100, currency: "RUB" }] });
    await open(me(["finance"]), { getReceipts: vi.fn().mockResolvedValue(four), listPaymentClients: list }, "/admin/finance");
    expect(await screen.findAllByRole("button", { name: /^Указать клиента/ })).toHaveLength(3);
    expect(screen.queryByText("Уже привязаны")).toBeNull();
    expect(screen.getByRole("link", { name: "Все без клиента: 9" }).getAttribute("href")).toBe("/admin/finance/receipts");
    await start("a");
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c1");
    await userEvent.click(submit());
    expect(await screen.findByText(/^Оплата отмечена: Вент/)).toBeTruthy();
    expect(list).toHaveBeenCalledTimes(2);
  });

  it("листание и сбой списка оплат не закрывают начатую привязку; закрытый раздел назван один раз", async () => {
    const list = vi.fn().mockResolvedValueOnce({ total: 150, items: [], commerce: null }).mockRejectedValue(new Error("сеть"));
    await open(me(["finance"]), { listPaymentClients: list }, "/admin/finance");
    await screen.findByText("Клиентов пока нет");
    await start("a");
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c1");
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    expect(await screen.findByText("Не удалось загрузить оплаты")).toBeTruthy();
    expect((screen.getByLabelText("Клиент") as HTMLSelectElement).value).toBe("c1");
    cleanup();
    const closed = () => vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403));
    await open(me(["finance"]), { listPaymentClients: closed(), getReceipts: closed() }, "/admin/finance");
    expect(await screen.findAllByText("Раздел закрыт")).toHaveLength(1);
  });

  it("смена тарифа перечитывает очередь: начатая форма остается, ушедший платеж назван", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValueOnce(queue({ total: 5, items: ["n1", "n2", "n3", "a", "b"].map((id) => item(id)) }))
      .mockRejectedValueOnce(new Error("сеть")).mockResolvedValue(queue({ total: 1, items: [item("n1")] }));
    // version меняет список оплат, когда клиенту сменили тариф
    const view = (version: number) => <ApiProvider api={{ getReceipts: get } as unknown as Api}><MemoryRouter><Receipts brief version={version} /></MemoryRouter></ApiProvider>;
    const { rerender } = render(view(0));
    await start("a");
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c2");
    const chosen = () => (screen.getByLabelText("Клиент") as HTMLSelectElement).value;
    rerender(view(1));
    expect(await screen.findByText(/Плательщик n3/)).toBeTruthy();
    expect(chosen()).toBe("c2");
    expect(screen.queryByText(/Плательщик b/)).toBeNull();
    rerender(view(2));
    await screen.findByText("Не удалось обновить поступления");
    expect(chosen()).toBe("c2");
    await userEvent.click(screen.getByRole("button", { name: "Повторить" }));
    expect(await screen.findByText(/Платежа, который вы открыли, в списке больше нет/)).toBeTruthy();
    expect(screen.queryByLabelText("Клиент")).toBeNull();
  });

  it("сбой поступлений не прячет оплаты; их экран относится к вкладке «Оплаты»", async () => {
    const list = vi.fn().mockResolvedValue({ total: 0, items: [], commerce: null });
    await open(me(["finance"]), { getReceipts: vi.fn().mockRejectedValue(new Error("сеть")), listPaymentClients: list }, "/admin/finance");
    expect(await screen.findByText("Не удалось загрузить поступления")).toBeTruthy();
    expect(screen.getByText("Клиентов пока нет")).toBeTruthy();
    cleanup();
    await open(me(["finance"]));
    expect(screen.getByRole("link", { name: "Оплаты" }).getAttribute("aria-current")).toBe("page");
    expect(screen.getByRole("link", { name: "← Оплаты" }).getAttribute("href")).toBe("/admin/finance");
  });
});
