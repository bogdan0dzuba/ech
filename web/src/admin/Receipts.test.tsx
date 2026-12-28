import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { createHttpApi } from "../api/client";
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
    { id: "c1", name: "Вент", site_url: "https://www.vent.example/", next_from: "2026-12-01", awaits_first_article: false, terms: "t1" },
    { id: "c2", name: "Сад", site_url: null, next_from: "2027-01-31", awaits_first_article: true, terms: "t2" },
  ], ...over,
});
const done = { id: "a", client_name: "Вент", period_from: "2026-12-01", period_to: "2026-12-31" };

async function open(who: Me, over: Partial<Api> = {}, path = "/admin/finance/receipts") {
  const api = {
    me: vi.fn().mockResolvedValue(who), getReceipts: vi.fn(async () => queue()), assignReceipt: vi.fn().mockResolvedValue(done), undoReceipt: vi.fn().mockResolvedValue({ id: "a" }), ...over,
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
    expect(api.assignReceipt).toHaveBeenCalledWith("a", { client_id: "c1", terms: "t1", period_from: "2026-12-01", period_to: "2027-02-28" });
    expect(await screen.findByText("Оплата отмечена: Вент, 01.12.2026 – 31.12.2026.")).toBeTruthy();
    expect(api.getReceipts).toHaveBeenCalledTimes(2);
  });

  it("кратная цене сумма период здесь не меняет: предложен месяц, как всегда", async () => {
    const priced = queue({ items: [item("a", { suggestion: { client_id: "c1", by: "site" } })] });
    await open(me(["finance"]), { getReceipts: vi.fn(async () => ({ ...priced, clients: priced.clients.map((c) => ({ ...c, price_minor: 1_200_000 })) })) });
    await start("a");
    expect((screen.getByLabelText("По") as HTMLInputElement).value).toBe("2026-12-31");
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
    expect(api.assignReceipt).toHaveBeenCalledWith("b", { client_id: "c2", terms: "t2", period_from: "2027-01-31", period_to: "2027-03-30" });
  });

  it("клиента в списке нет: добавить его может тот, кому открыты «Клиенты», а сразу с оплатой тот, кто назначает тариф", async () => {
    const link = () => screen.queryByRole("link", { name: /^Добавьте клиента/ })?.getAttribute("href");
    for (const [sections, href] of [[["receipts"], undefined], [["receipts", "clients"], "/admin/clients?add=1"], [["receipts", "clients", "service_packages"], "/admin/clients?add=1&receipt=b"]] as const) {
      await open(me([...sections]));
      await start("b");
      expect(link()).toBe(href);
      await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c1");
      expect(link()).toBeUndefined();
      cleanup();
    }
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
    const overlaps = [{ period_from: "2026-12-05", period_to: "2027-01-04", same_money: true, payment_id: "p9" }];
    const assign = vi.fn().mockRejectedValueOnce(new ApiRequestError("period_overlap", 409, { overlaps })).mockResolvedValue(done);
    await open(me(["receipts"]), { assignReceipt: assign });
    await start("a");
    await userEvent.click(submit());
    await userEvent.click(await screen.findByRole("button", { name: "Это та же оплата, связать" }));
    expect(assign).toHaveBeenLastCalledWith("a", { client_id: "c1", terms: "t1", period_from: "2026-12-05", period_to: "2027-01-04", payment_id: "p9" });
  });

  it("весь путь через настоящий разбор ответа: номер записи из отказа уходит обратно, без номера связывать не предлагаем", async () => {
    const same = { period_from: "2026-12-01", period_to: "2026-12-31", same_money: true };
    const answers = [[409, { error: "same_money_entered", overlaps: [{ ...same, payment_id: "p9" }] }], [409, { error: "payment_changed" }], [409, { error: "same_money_entered", overlaps: [same] }]] as const;
    const sent: unknown[] = [];
    const http = createHttpApi("https://api.test", (async (_: string, init: RequestInit) => {
      const [status, body] = answers[sent.length];
      sent.push(JSON.parse(String(init.body)));
      return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    }) as unknown as typeof fetch);
    await open(me(["receipts"]), { assignReceipt: http.assignReceipt });
    await start("a");
    await userEvent.click(submit());
    await userEvent.click(await screen.findByRole("button", { name: "Это та же оплата, связать" }));
    expect(sent[1]).toEqual({ client_id: "c1", terms: "t1", period_from: same.period_from, period_to: same.period_to, payment_id: "p9" });
    expect(await screen.findByText(/Записи об оплате, с которой вы связывали/)).toBeTruthy();
    await vi.waitFor(() => expect(submit().disabled).toBe(false));
    await userEvent.click(submit());
    expect(await screen.findByText(/Такую же сумму уже внесли вручную/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Это та же оплата, связать" })).toBeNull();
  });

  it("такую же сумму внесли вручную за другой период: связать или явно отметить отдельно", async () => {
    const overlaps = [{ period_from: "2026-11-01", period_to: "2026-11-30", same_money: true, payment_id: "p9" }];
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
    expect(assign).toHaveBeenLastCalledWith("a", { client_id: "c1", terms: "t1", period_from: "2026-12-01", period_to: "2026-12-31", confirm_other_payment: true });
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
    const recent = [{ ...done, payment_id: "p1", day: "2026-12-18", amount_minor: 3_600_000, currency: "RUB" }];
    const api = await open(me([], "super_admin"), { getReceipts: vi.fn().mockResolvedValue(queue({ recent })) });
    await userEvent.click(screen.getByRole("button", { name: /Отменить привязку: Вент/ }));
    expect(api.undoReceipt).not.toHaveBeenCalled();
    const row = screen.getByText(/Отметка об оплате снимется/).parentElement!;
    await userEvent.click(within(row).getByRole("button", { name: "Отменить привязку" }));
    expect(api.undoReceipt).toHaveBeenCalledWith("a", "p1");
    expect(await screen.findByText("Привязка отменена, платеж вернулся в очередь.")).toBeTruthy();
  });

  it("пока ответ идет, клиента и период не поменять: предупреждение по одному клиенту не попадет к другому", async () => {
    let refuse: (e: unknown) => void = () => {};
    const assign = vi.fn().mockImplementationOnce(() => new Promise((_, no) => { refuse = no; })).mockResolvedValue(done);
    const clients = queue().clients.map((c) => ({ ...c, awaits_first_article: false }));
    await open(me(["receipts"]), { assignReceipt: assign, getReceipts: vi.fn().mockResolvedValue(queue({ clients })) });
    await start("a");
    await userEvent.click(submit());
    for (const label of ["Клиент", "Оплачено с", "По"]) expect((screen.getByLabelText(label) as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "3 мес." }) as HTMLButtonElement).disabled).toBe(true);
    refuse(new ApiRequestError("same_money_entered", 409, { overlaps: [{ period_from: "2026-11-01", period_to: "2026-11-30", same_money: true, payment_id: "p9" }] }));
    expect(await screen.findByRole("button", { name: "Это та же оплата, связать" })).toBeTruthy();
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c2");
    expect(screen.queryByRole("button", { name: "Это та же оплата, связать" })).toBeNull();
  });

  it("ответ пришел, когда начали другой платеж: его форма остается", async () => {
    let finish: (r: typeof done) => void = () => {};
    await open(me(["receipts"]), { assignReceipt: vi.fn(() => new Promise<typeof done>((ok) => { finish = ok; })) });
    await start("a");
    await userEvent.click(submit());
    await start("b");
    finish(done);
    expect(await screen.findByText(/Оплата отмечена: Вент/)).toBeTruthy();
    expect(screen.getByRole("form", { name: "Чей это платеж: Плательщик b" })).toBeTruthy();
  });

  const pressSame = async () => userEvent.click(await screen.findByRole("button", { name: "Это та же оплата, связать" }));
  const value = (label: string) => (screen.getByLabelText(label) as HTMLInputElement).value;
  const sameMoney = () => new ApiRequestError("same_money_entered", 409, { overlaps: [{ period_from: "2026-12-05", period_to: "2027-01-04", same_money: true, payment_id: "p9" }] });
  /** Запись аннулировали: у клиента сдвинулось начало следующего периода. */
  const annulled = (i: number, over = {}) => queue({ clients: queue().clients.map((c, n) => (n === i ? { ...c, next_from: "2026-11-01", ...over } : c)) });

  it("запись аннулировали: клиент и введенные даты остаются в форме, повтор уходит с ними; потом смена тарифа период предлагает", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockImplementation(async () => annulled(0));
    const assign = vi.fn().mockRejectedValueOnce(sameMoney()).mockRejectedValue(new ApiRequestError("payment_changed", 409));
    const view = (version: number) => <ApiProvider api={{ getReceipts: get, assignReceipt: assign } as unknown as Api}><MemoryRouter><Receipts version={version} /></MemoryRouter></ApiProvider>;
    const { rerender } = render(view(0));
    await start("b");
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c1");
    fireEvent.change(screen.getByLabelText("Оплачено с"), { target: { value: "2027-03-05" } });
    fireEvent.change(screen.getByLabelText("По"), { target: { value: "2027-03-18" } });
    await userEvent.click(submit());
    await pressSame();
    expect(await screen.findByText(/Записи об оплате, с которой вы связывали/)).toBeTruthy();
    await vi.waitFor(() => expect(submit().disabled).toBe(false));
    expect([value("Клиент"), value("Оплачено с"), value("По")]).toEqual(["c1", "2027-03-05", "2027-03-18"]);
    expect(screen.queryByText(/период предложен заново/)).toBeNull();
    expect(screen.queryByText(/Такую же сумму уже внесли/)).toBeNull();
    await userEvent.click(submit());
    expect(assign).toHaveBeenLastCalledWith("b", { client_id: "c1", terms: "t1", period_from: "2027-03-05", period_to: "2027-03-18" });
    await vi.waitFor(() => expect(submit().disabled).toBe(false));
    get.mockResolvedValue(annulled(0, { next_from: "2027-02-01", terms: "t9" }));
    rerender(view(1));
    expect(await screen.findByText(/период предложен заново/)).toBeTruthy();
    expect(value("Оплачено с")).toBe("2027-02-01");
    // период ввели поверх предложенного: после нового отказа про «предложен заново» уже не говорим
    fireEvent.change(screen.getByLabelText("Оплачено с"), { target: { value: "2027-02-02" } });
    get.mockImplementation(async () => annulled(0, { next_from: "2027-01-15", terms: "t9" }));
    await userEvent.click(submit());
    await vi.waitFor(() => expect(submit().disabled).toBe(false));
    expect(value("Оплачено с")).toBe("2027-02-02");
    expect(screen.queryByText(/период предложен заново/)).toBeNull();
  });

  it("после отказа платеж ушел из списка: причина отказа все равно видна", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValue(queue({ items: [item("b")] }));
    await open(me(["receipts"]), { getReceipts: get, assignReceipt: vi.fn().mockRejectedValue(new ApiRequestError("terms_changed", 409)) });
    await start("a");
    await userEvent.click(submit());
    expect(await screen.findByText(/Платежа, который вы открыли, в списке больше нет/)).toBeTruthy();
    expect(screen.getByText(/Плательщик a, .*Платеж не привязан/)).toBeTruthy();
  });

  it("запись аннулировали, а период был предложенный: предлагаем новый, отказ остается на виду", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValue(annulled(0));
    await open(me(["receipts"]), { getReceipts: get, assignReceipt: vi.fn().mockRejectedValueOnce(sameMoney()).mockRejectedValue(new ApiRequestError("payment_changed", 409)) });
    await start("a");
    await userEvent.click(screen.getByRole("button", { name: "3 мес." })); // введенное для клиента не переживает смену клиента
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c2");
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c1");
    await userEvent.click(submit());
    await pressSame();
    expect(await screen.findByText(/период предложен заново/)).toBeTruthy();
    expect(screen.getByText(/Записи об оплате, с которой вы связывали/)).toBeTruthy();
    expect([value("Клиент"), value("Оплачено с"), value("По")]).toEqual(["c1", "2026-11-01", "2026-11-30"]);
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c2");
    expect(screen.queryByText(/Записи об оплате, с которой вы связывали/)).toBeNull();
  });

  it("до первой статьи после отказа остаются месяцы, а невидимая дата начала берется свежая", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValue(annulled(1));
    const assign = vi.fn().mockRejectedValueOnce(sameMoney()).mockRejectedValueOnce(new ApiRequestError("payment_changed", 409)).mockResolvedValue(done);
    await open(me(["receipts"]), { getReceipts: get, assignReceipt: assign });
    await start("b");
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c2");
    await userEvent.clear(screen.getByLabelText("Оплачено месяцев"));
    await userEvent.type(screen.getByLabelText("Оплачено месяцев"), "3");
    await userEvent.click(submit());
    await pressSame();
    await screen.findByText(/Записи об оплате, с которой вы связывали/);
    await vi.waitFor(() => expect(submit().disabled).toBe(false));
    expect(value("Оплачено месяцев")).toBe("3");
    await userEvent.click(submit());
    expect(assign).toHaveBeenLastCalledWith("b", { client_id: "c2", terms: "t2", period_from: "2026-11-01", period_to: "2027-01-31" });
  });

  it("тариф сменили: клиент остается, введенный период предложен заново по новому тарифу", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValue(annulled(0, { terms: "t9" }));
    await open(me(["receipts"]), { getReceipts: get, assignReceipt: vi.fn().mockRejectedValue(new ApiRequestError("terms_changed", 409)) });
    await start("a");
    await userEvent.click(screen.getByRole("button", { name: "3 мес." }));
    await userEvent.click(submit());
    expect(await screen.findByText(/период предложен заново/)).toBeTruthy();
    expect(screen.getByText(/Тариф клиента изменился\. Платеж не привязан/)).toBeTruthy();
    expect([value("Клиент"), value("Оплачено с"), value("По")]).toEqual(["c1", "2026-11-01", "2026-11-30"]);
    expect(get).toHaveBeenCalledTimes(2);
  });

  it("начало не вводили, только «3 мес.»: после аннулирования период предложен заново", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValue(annulled(0));
    await open(me(["receipts"]), { getReceipts: get, assignReceipt: vi.fn().mockRejectedValueOnce(sameMoney()).mockRejectedValue(new ApiRequestError("payment_changed", 409)) });
    await start("a");
    await userEvent.click(screen.getByRole("button", { name: "3 мес." }));
    await userEvent.click(submit());
    await pressSame();
    expect(await screen.findByText(/период предложен заново/)).toBeTruthy();
    expect([value("Оплачено с"), value("По")]).toEqual(["2026-11-01", "2026-11-30"]);
  });

  it("после отказа очередь не перечиталась: отправить нельзя, пока не повторят; сменили и тариф, период новый", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockRejectedValueOnce(new ApiRequestError("server_error", 500)).mockResolvedValue(annulled(0, { terms: "t9" }));
    await open(me(["receipts"]), { getReceipts: get, assignReceipt: vi.fn().mockRejectedValueOnce(sameMoney()).mockRejectedValue(new ApiRequestError("payment_changed", 409)) });
    await start("a");
    fireEvent.change(screen.getByLabelText("Оплачено с"), { target: { value: "2026-12-03" } });
    await userEvent.click(submit());
    await pressSame();
    expect(await screen.findByText("Не удалось обновить поступления")).toBeTruthy();
    expect(submit().disabled).toBe(true);
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c2");
    expect(submit().disabled).toBe(true);
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c1");
    fireEvent.change(screen.getByLabelText("Оплачено с"), { target: { value: "2026-12-03" } });
    await userEvent.click(screen.getByRole("button", { name: "Повторить" }));
    expect(await screen.findByText(/период предложен заново/)).toBeTruthy();
    expect([value("Оплачено с"), value("По")]).toEqual(["2026-11-01", "2026-11-30"]);
    expect(submit().disabled).toBe(false);
  });

  it("клиента убрали из списка, пока форма открыта: сказано, что выбрать другого", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValue(queue({ clients: [queue().clients[1]] }));
    await open(me(["receipts"]), { getReceipts: get, assignReceipt: vi.fn().mockRejectedValue(new ApiRequestError("terms_changed", 409)) });
    await start("a");
    await userEvent.click(submit());
    expect(await screen.findByText("Этого клиента больше нельзя выбрать. Укажите другого.")).toBeTruthy();
    expect(submit().disabled).toBe(true);
  });

  it("отказ пришел, когда форм уже нет, а список не перечитался: причина рядом с ошибкой загрузки", async () => {
    let refuse: (e: unknown) => void = () => {};
    const get = vi.fn().mockResolvedValueOnce(queue()).mockRejectedValue(new ApiRequestError("server_error", 500));
    await open(me(["receipts"]), { getReceipts: get, assignReceipt: vi.fn(() => new Promise<typeof done>((_, no) => { refuse = no; })) });
    await start("a");
    await userEvent.click(submit());
    await start("b");
    await userEvent.click(screen.getByRole("button", { name: "Отмена" }));
    await act(async () => refuse(new ApiRequestError("payment_changed", 409)));
    expect(await screen.findByText("Не удалось загрузить поступления")).toBeTruthy();
    expect(screen.getByText(/Плательщик a, .*Платеж не привязан/)).toBeTruthy();
  });

  it("обе отправки в пути: отказ по первому платежу не стирается успехом второго", async () => {
    let refuse: (e: unknown) => void = () => {}, finish: (r: typeof done) => void = () => {};
    const assign = vi.fn((id: string) => new Promise<typeof done>((ok, no) => { if (id === "a") refuse = no; else finish = ok; }));
    await open(me(["receipts"]), { assignReceipt: assign as unknown as Api["assignReceipt"] });
    await start("a");
    await userEvent.click(submit());
    await start("b");
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c1");
    await userEvent.click(submit());
    await act(async () => refuse(new ApiRequestError("terms_changed", 409)));
    await act(async () => finish({ ...done, id: "b" }));
    expect(await screen.findByText(/Оплата отмечена/)).toBeTruthy();
    expect(screen.getByText(/Плательщик a, .*Платеж не привязан/)).toBeTruthy();
  });

  it("отказ пришел, когда начали другой платеж: назван платеж, вторая форма на месте", async () => {
    let refuse: (e: unknown) => void = () => {};
    await open(me(["receipts"]), { assignReceipt: vi.fn(() => new Promise<typeof done>((_, no) => { refuse = no; })) });
    await start("a");
    await userEvent.click(submit());
    await start("b");
    await act(async () => refuse(new ApiRequestError("terms_changed", 409)));
    expect((await screen.findByText(/Плательщик a, .*Платеж не привязан/)).textContent).toMatch(/36.000/);
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c1");
    expect(screen.getByText(/Плательщик a, .*Платеж не привязан/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Отмена" }));
    expect(screen.queryByText(/Платеж не привязан/)).toBeNull();
  });

  it("привязку уже заменили в другой вкладке: сказано, список перечитан, вопрос закрыт", async () => {
    const recent = [{ ...done, payment_id: "p1", day: "2026-12-18", amount_minor: 3_600_000, currency: "RUB" }];
    const get = vi.fn().mockResolvedValueOnce(queue({ recent })).mockResolvedValue(queue({ recent: [{ ...recent[0], payment_id: "p2", client_name: "Сад" }] }));
    await open(me([], "super_admin"), { getReceipts: get, undoReceipt: vi.fn().mockRejectedValue(new ApiRequestError("receipt_not_linked", 409)) });
    await userEvent.click(screen.getByRole("button", { name: /Отменить привязку: Вент/ }));
    await userEvent.click(screen.getByRole("button", { name: "Отменить привязку" }));
    expect(await screen.findByText(/Эту привязку уже отменили или заменили/)).toBeTruthy();
    expect(await screen.findByText(/^Сад/)).toBeTruthy();
    expect(screen.queryByText(/Отметка об оплате снимется/)).toBeNull();
  });

  it("давнюю привязку владелец находит по «Показать еще»", async () => {
    const row = (n: number) => ({ ...done, id: `t${n}`, payment_id: `p${n}`, client_name: `Клиент ${n}`, day: "2026-12-18", amount_minor: 100, currency: "RUB" });
    const linked = vi.fn().mockResolvedValue({ items: [row(1), row(2)], more: false });
    await open(me([], "super_admin"), { getReceipts: vi.fn().mockResolvedValue(queue({ recent: [row(1)], recent_more: true })), getLinkedReceipts: linked });
    expect(screen.queryByText(/Клиент 2/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Показать еще" }));
    expect(await screen.findByText(/Клиент 2/)).toBeTruthy();
    expect(linked).toHaveBeenCalledWith(101);
    expect(screen.queryByRole("button", { name: "Показать еще" })).toBeNull();
  });

  it("два платежа одного клиента: после первого период во второй форме сдвинулся сам", async () => {
    const { clients } = queue();
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValue(queue({ items: [item("b")], clients: [{ ...clients[0], next_from: "2027-01-01" }, clients[1]] }));
    let finish: (r: typeof done) => void = () => {};
    await open(me(["receipts"]), { getReceipts: get, assignReceipt: vi.fn(() => new Promise<typeof done>((ok) => { finish = ok; })) });
    await start("a");
    await userEvent.click(submit());
    await start("b");
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c1");
    finish(done);
    await vi.waitFor(() => expect((screen.getByLabelText("Оплачено с") as HTMLInputElement).value).toBe("2027-01-01"));
  });

  it("длинный список пришел после перечитывания очереди: показан свежий", async () => {
    const row = (n: number) => ({ ...done, id: `t${n}`, payment_id: `p${n}`, client_name: `Клиент ${n}`, day: "2026-12-18", amount_minor: 100, currency: "RUB" });
    let late: (v: unknown) => void = () => {};
    const get = vi.fn().mockResolvedValueOnce(queue({ recent: [row(1)], recent_more: true })).mockResolvedValue(queue({ recent: [row(3)] }));
    await open(me([], "super_admin"), { getReceipts: get, getLinkedReceipts: vi.fn(() => new Promise((ok) => { late = ok; })) as unknown as Api["getLinkedReceipts"] });
    await userEvent.click(screen.getByRole("button", { name: "Показать еще" }));
    await start("a");
    await userEvent.click(submit());
    expect(await screen.findByText(/Клиент 3/)).toBeTruthy();
    await act(async () => late({ items: [row(1), row(2)], more: false }));
    expect(screen.queryByText(/Клиент 2/)).toBeNull();
    expect(screen.getByText(/Клиент 3/)).toBeTruthy();
  });

  it("больше тысячи привязок за раз не просим", async () => {
    const row = (n: number) => ({ ...done, id: `t${n}`, payment_id: `p${n}`, client_name: `Клиент ${n}`, day: "2026-12-18", amount_minor: 100, currency: "RUB" });
    const recent = Array.from({ length: 950 }, (_, i) => row(i));
    const linked = vi.fn().mockResolvedValue({ items: [...recent, ...Array.from({ length: 50 }, (_, i) => row(950 + i))], more: true });
    await open(me([], "super_admin"), { getReceipts: vi.fn().mockResolvedValue(queue({ recent, recent_more: true })), getLinkedReceipts: linked });
    fireEvent.click(screen.getByText("Показать еще"));
    await vi.waitFor(() => expect(screen.queryByText("Показать еще")).toBeNull());
    expect(linked).toHaveBeenCalledWith(1000);
  });

  const refused = () => new ApiRequestError("payment_changed", 409);
  /** Экран, которому можно сказать «сменили тариф»: очередь перечитывается без спроса. */
  const screenOf = (api: Record<string, unknown>) => {
    const view = (version: number) => <ApiProvider api={api as unknown as Api}><MemoryRouter><Receipts version={version} /></MemoryRouter></ApiProvider>;
    const { rerender } = render(view(0));
    return (version: number) => rerender(view(version));
  };

  it("двойное касание «Отметить» не открывает следующий платеж и не стирает итог", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValue(queue({ items: [item("b")] }));
    await open(me(["receipts"]), { getReceipts: get });
    await start("a");
    await userEvent.click(submit());
    await screen.findByText(/^Оплата отмечена/);
    await start("b");
    expect(screen.queryByRole("form")).toBeNull();
    expect(screen.getByText(/^Оплата отмечена/)).toBeTruthy();
    await new Promise((ok) => setTimeout(ok, 650));
    await start("b");
    expect(screen.getByRole("form", { name: "Чей это платеж: Плательщик b" })).toBeTruthy();
  });

  it("список после отказа не обновился: у кнопки сказано почему, обновить можно на месте", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockRejectedValueOnce(new Error("сеть")).mockResolvedValue(queue());
    await open(me(["receipts"]), { getReceipts: get, assignReceipt: vi.fn().mockRejectedValue(refused()) });
    await start("a");
    expect(screen.queryByText(/Отправить пока нельзя/)).toBeNull();
    await userEvent.click(submit());
    expect(await screen.findByText(/Отправить пока нельзя: список платежей не обновился/)).toBeTruthy();
    expect(submit().disabled).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Обновить список" }));
    await vi.waitFor(() => expect(submit().disabled).toBe(false));
    expect(screen.queryByText(/Отправить пока нельзя/)).toBeNull();
  });

  it("список не обновился без отказа: он прежний, отправлять можно", async () => {
    const version = screenOf({ getReceipts: vi.fn().mockResolvedValueOnce(queue()).mockRejectedValue(new Error("сеть")) });
    await start("a");
    version(1);
    await screen.findByText("Не удалось обновить поступления");
    expect(submit().disabled).toBe(false);
    expect(screen.queryByText(/Отправить пока нельзя/)).toBeNull();
  });

  it("отказ пришел после перечитывания: устарела та очередь, что на экране, а не та, с которой отправляли", async () => {
    let refuse: (e: unknown) => void = () => {};
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValueOnce(queue({ total: 7 })).mockRejectedValue(new Error("сеть"));
    const version = screenOf({ getReceipts: get, assignReceipt: vi.fn(() => new Promise((_, no) => { refuse = no; })) });
    await start("a");
    await userEvent.click(submit());
    version(1);
    await screen.findByText(/из 7/);
    await act(async () => refuse(refused()));
    await screen.findByText("Не удалось обновить поступления");
    expect(submit().disabled).toBe(true);
  });

  /** Отказ сразу после отрисовки очереди «из 7», раньше отложенных эффектов: так тест выше изредка падал в CI. */
  const refusedAtOnce = async (third: () => Promise<ReturnType<typeof queue>>) => {
    let refuse: (e: unknown) => void = () => {};
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValueOnce(queue({ total: 7 })).mockImplementation(third);
    const version = screenOf({ getReceipts: get, assignReceipt: vi.fn(() => new Promise((_, no) => { refuse = no; })) });
    await start("a");
    fireEvent.change(screen.getByLabelText("Оплачено с"), { target: { value: "2026-12-03" } });
    await userEvent.click(submit());
    const seen = new MutationObserver(() => { if (/из 7/.test(document.body.textContent ?? "")) { seen.disconnect(); refuse(refused()); } });
    seen.observe(document.body, { childList: true, subtree: true, characterData: true });
    version(1);
    await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(3));
  };

  it("отказ пришел в тот же миг, что и новая очередь: устарела уже она", async () => {
    await refusedAtOnce(() => Promise.reject(new Error("сеть")));
    await screen.findByText("Не удалось обновить поступления");
    expect(submit().disabled).toBe(true);
  });

  it("отказ пришел в тот же миг, что и новая очередь: введенные даты остаются", async () => {
    await refusedAtOnce(async () => annulled(0));
    await vi.waitFor(() => expect(submit().disabled).toBe(false));
    expect([value("Оплачено с"), screen.queryByText(/период предложен заново/)]).toEqual(["2026-12-03", null]);
  });

  it("пока ответ шел, очередь перечитали: введенные даты ждут очереди после отказа и остаются", async () => {
    let refuse: (e: unknown) => void = () => {};
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValueOnce(queue({ total: 7 })).mockResolvedValue(annulled(0));
    const version = screenOf({ getReceipts: get, assignReceipt: vi.fn(() => new Promise((_, no) => { refuse = no; })) });
    await start("a");
    fireEvent.change(screen.getByLabelText("Оплачено с"), { target: { value: "2026-12-03" } });
    await userEvent.click(submit());
    version(1);
    await screen.findByText(/из 7/);
    await act(async () => refuse(refused()));
    await vi.waitFor(() => expect(submit().disabled).toBe(false));
    expect(get).toHaveBeenCalledTimes(3);
    expect([value("Оплачено с"), screen.queryByText(/период предложен заново/)]).toEqual(["2026-12-03", null]);
  });

  it("клиента сменили после ввода дат: введенное больше не его, после отказа период новый", async () => {
    const get = vi.fn().mockResolvedValueOnce(queue()).mockResolvedValue(annulled(0));
    await open(me(["receipts"]), { getReceipts: get, assignReceipt: vi.fn().mockRejectedValue(refused()) });
    await start("a");
    fireEvent.change(screen.getByLabelText("Оплачено с"), { target: { value: "2026-12-03" } });
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c2");
    await userEvent.selectOptions(screen.getByLabelText("Клиент"), "c1");
    await userEvent.click(submit());
    expect(await screen.findByText(/период предложен заново/)).toBeTruthy();
    expect(value("Оплачено с")).toBe("2026-11-01");
  });

  it("«связать» не нажать, пока список читается и когда клиента в нем уже нет", async () => {
    let ready: (v: ReceiptQueue) => void = () => {};
    const get = vi.fn().mockResolvedValueOnce(queue()).mockImplementationOnce(() => new Promise((ok) => { ready = ok; }));
    const version = screenOf({ getReceipts: get, assignReceipt: vi.fn().mockRejectedValue(sameMoney()) });
    await start("a");
    await userEvent.click(submit());
    const link = async () => (await screen.findByRole("button", { name: "Это та же оплата, связать" })) as HTMLButtonElement;
    expect((await link()).disabled).toBe(false);
    version(1);
    expect((await link()).disabled).toBe(true);
    await act(async () => ready(queue({ clients: [queue().clients[1]] })));
    await screen.findByText("Этого клиента больше нельзя выбрать. Укажите другого.");
    expect((await link()).disabled).toBe(true);
  });

  it("платеж, по которому отказали, открыли заново: прежний отказ не висит", async () => {
    let refuse: (e: unknown) => void = () => {};
    await open(me(["receipts"]), { assignReceipt: vi.fn(() => new Promise<typeof done>((_, no) => { refuse = no; })) });
    await start("a");
    await userEvent.click(submit());
    await start("b");
    await act(async () => refuse(refused()));
    await screen.findByText(/Плательщик a, .*Платеж не привязан/);
    await start("a");
    expect(screen.queryByText(/Платеж не привязан/)).toBeNull();
  });

  it("тариф назначили при открытой форме: пока список читается, не отправить, потом период новый", async () => {
    const clients = queue().clients;
    let ready: (v: ReceiptQueue) => void = () => {};
    const get = vi.fn().mockResolvedValueOnce(queue()).mockImplementationOnce(() => new Promise((ok) => { ready = ok; })).mockResolvedValue(queue());
    const assign = vi.fn().mockResolvedValue(done);
    const view = (version: number) => <ApiProvider api={{ getReceipts: get, assignReceipt: assign } as unknown as Api}><MemoryRouter><Receipts version={version} /></MemoryRouter></ApiProvider>;
    const { rerender } = render(view(0));
    await start("a");
    await userEvent.click(screen.getByRole("button", { name: "3 мес." }));
    rerender(view(1));
    expect(submit().disabled).toBe(true);
    ready(queue({ clients: [{ ...clients[0], next_from: "2027-02-01", awaits_first_article: true, terms: "t9" }, clients[1]] }));
    expect(await screen.findByText(/Тариф или оплаты клиента изменились, период предложен заново/)).toBeTruthy();
    expect((screen.getByLabelText("Оплачено месяцев") as HTMLInputElement).value).toBe("1");
    await userEvent.click(submit());
    expect(assign).toHaveBeenCalledWith("a", { client_id: "c1", terms: "t9", period_from: "2027-02-01", period_to: "2027-02-28" });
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
    const four = queue({ total: 9, items: ["a", "b", "d", "e"].map((id) => item(id)), recent: [{ ...done, id: "z", payment_id: "pz", day: "2026-12-01", amount_minor: 100, currency: "RUB" }] });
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
