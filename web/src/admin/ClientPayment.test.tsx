import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { normalizeFinClientCard, normalizePackageView } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me, type PackageKind } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import type { ReceiptItem, ReceiptQueue } from "./receiptTypes";
import ServicePackagePanel from "./ServicePackage";

const me = (...sections: string[]): Me => ({
  user: { id: "u", display_name: "Менеджер", yandex_login: "v", email: null, yandex_linked: true }, client: { id: "c", name: "К", slug: "k" },
  platform_role: "admin", membership_role: "owner", admin_sections: sections, connections: [], site: null,
});
const plans = [{ id: "p", title: "Старт", articles_per_month: 30, term_months: 3, price_minor: 1_500_000, active: true }];
const view = (kind: PackageKind = "paid", over = {}) => normalizePackageView({ plans, ends_on: "2027-03-27", package: { id: "k", title: "Старт", articles_per_month: 30, term_months: 3, started_on: "2026-12-28", opening_balance: 0, closed: false, closed_reason: null, plan_id: "p", kind, price_minor: 1_500_000 }, ...over });
const item = (id: string, by?: string): ReceiptItem => ({ id, day: "2026-12-27", amount_minor: 1_500_000, currency: "RUB", payer: `ООО ${id}`, purpose: "По счету", suggestion: by ? { client_id: by, by: "site" } : null });
const client = (id: string, name: string) => ({ id, name, site_url: `https://${id}.example`, next_from: "2026-12-28", awaits_first_article: false, terms: "t", price_minor: 1_500_000 });
const queue = (items: ReceiptItem[], over: Partial<ReceiptQueue> = {}): ReceiptQueue => ({ account: "ECHO AI", today: "2026-12-28", total: items.length, read_at: "2026-12-28T09:00:00+00:00", read_failed: false, items, clients: [client("c1", "Трендум"), client("c2", "Сад")], ...over });
const fin = (state: string, over = {}) => normalizeFinClientCard({ id: "c1", name: "Трендум", site_url: "https://c1.example", payment: { state, period_to: state === "paid" ? "2027-01-27" : null }, commerce: { finance_status: state === "paid" ? "paid" : "awaiting_payment", price_minor: 1_500_000, next_payment_on: "2026-12-28", paid_until: state === "paid" ? "2027-01-27" : null }, payments: [], candidates: [], today: "2026-12-28", ...over });

function Ready(props: { onChanged?: () => void; onManualPay?: () => void }) {
  return useSession().state.status === "ready" ? <ServicePackagePanel clientId="c1" name="c1.example" onClose={() => {}} {...props} /> : null;
}
function open(who: Me, over: Partial<Record<keyof Api, unknown>> = {}, props: Parameters<typeof Ready>[0] = {}) {
  const api = { me: vi.fn().mockResolvedValue(who), getClientPackage: vi.fn().mockResolvedValue(view()), getReceipts: vi.fn().mockResolvedValue(queue([item("Сад", "c2"), item("А"), item("Мой", "c1")])),
    getPaymentClient: vi.fn().mockResolvedValue(fin("no_data")), assignReceipt: vi.fn().mockResolvedValue({ id: "Мой", client_name: "Трендум", period_from: "2026-12-28", period_to: "2027-01-27" }), ...over };
  render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Ready {...props} /></MemoryRouter></SessionProvider></ApiProvider>);
  return api;
}
const pay = async () => within(await screen.findByRole("region", { name: "Оплата" }));
const FULL = ["clients", "service_packages", "receipts"];

it("тариф и оплата в одном окне: свой платеж найден сам, клиента не спрашивают, привязка та же", async () => {
  const onChanged = vi.fn();
  const api = open(me(...FULL), { getClientPackage: vi.fn().mockResolvedValue(normalizePackageView({ plans })), assignClientPackage: vi.fn().mockResolvedValue(view()) }, { onChanged });
  expect(await screen.findByText(/Оплату отметите здесь же/)).toBeTruthy();
  expect(screen.queryByRole("region", { name: "Оплата" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Назначить" }));
  expect(await screen.findByText("Тариф назначен. Оплата ниже, в этом же окне.")).toBeTruthy();
  const box = await pay();
  await box.findByText("Платеж с расчетного счета нашелся:");
  expect(box.getAllByRole("listitem")).toHaveLength(1);
  fireEvent.click(box.getByRole("button", { name: "Отметить оплату: ООО Мой, 27.12.2026" }));
  expect(box.queryByLabelText("Клиент")).toBeNull();
  expect(box.getByText("Адрес c1.example указан в назначении платежа.")).toBeTruthy();
  fireEvent.click(box.getByRole("button", { name: "Отметить оплату" }));
  expect(await box.findByText("Оплата отмечена: Трендум, 28.12.2026 – 27.01.2027.")).toBeTruthy();
  expect(api.assignReceipt).toHaveBeenCalledWith("Мой", { client_id: "c1", terms: "t", period_from: "2026-12-28", period_to: "2027-01-27" });
  expect(screen.queryByText(/^Тариф назначен/)).toBeNull();
  expect(onChanged).toHaveBeenCalledTimes(2);
  expect(api.getPaymentClient).not.toHaveBeenCalled(); // суммы и история оплат этому сотруднику закрыты
  expect(box.queryByText(/вручную/)).toBeNull();
});

it("чужой платеж стоит последним, подписан и предупреждает", async () => {
  open(me(...FULL));
  const box = await pay();
  fireEvent.click(await box.findByRole("button", { name: "Другие платежи: 2" }));
  expect(box.getAllByRole("listitem").map((x) => /ООО (\S+),/.exec(x.textContent!)![1])).toEqual(["Мой", "А", "Сад"]);
  expect(box.getByText(/^Похоже, другой клиент: .*Сад/)).toBeTruthy();
  fireEvent.click(box.getByRole("button", { name: /ООО Сад/ }));
  expect(box.getByText(/платеж другого клиента: .*Сад/)).toBeTruthy();
  fireEvent.click(box.getByRole("button", { name: "Отмена" }));
  fireEvent.click(box.getByRole("button", { name: /ООО А/ }));
  expect(box.getByText(/по выписке не видно/)).toBeTruthy();
});

it("«ДДС и финансы»: видно, оплачено ли, ввод вручную рядом; после отметки состояние новое", async () => {
  const getPaymentClient = vi.fn().mockResolvedValueOnce(fin("no_data")).mockResolvedValue(fin("paid"));
  open(me("clients", "finance"), { getPaymentClient });
  const box = await pay();
  expect(await box.findByText("Ожидается оплата")).toBeTruthy();
  expect(box.getByRole("link", { name: "Внести вручную" }).getAttribute("href")).toBe("/admin/finance/payments/c1?pay=1");
  fireEvent.click(box.getByRole("button", { name: /ООО Мой/ }));
  fireEvent.click(box.getByRole("button", { name: "Отметить оплату" }));
  expect(await box.findByText(/Оплачен/, { selector: ".badge" })).toBeTruthy();
});

it("пришло ровно за три месяца: период предложен на три; некратная сумма на один", async () => {
  const waits = { ...client("c1", "Трендум"), awaits_first_article: true };
  open(me(...FULL), { getReceipts: vi.fn().mockResolvedValue(queue([{ ...item("Три", "c1"), amount_minor: 4_500_000 }, { ...item("Два", "c1"), amount_minor: 2_000_000 }], { clients: [waits] })) });
  const box = await pay();
  fireEvent.click(await box.findByRole("button", { name: /ООО Три/ }));
  expect((box.getByLabelText("Оплачено месяцев") as HTMLInputElement).value).toBe("3");
  fireEvent.click(box.getByRole("button", { name: "Отмена" }));
  fireEvent.click(box.getByRole("button", { name: /ООО Два/ }));
  expect((box.getByLabelText("Оплачено месяцев") as HTMLInputElement).value).toBe("1");
  expect(box.getByText(/По тарифу за этот период/)).toBeTruthy();
});

it("больше трех лет сразу не предлагаем: сервер такой период не примет", async () => {
  const waits = { ...client("c1", "Трендум"), awaits_first_article: true };
  open(me(...FULL), { getReceipts: vi.fn().mockResolvedValue(queue([{ ...item("Год", "c1"), amount_minor: 36 * 1_500_000 }, { ...item("Век", "c1"), amount_minor: 37 * 1_500_000 }], { clients: [waits] })) });
  const box = await pay();
  for (const [who, months] of [["Год", "36"], ["Век", "1"]]) {
    fireEvent.click(await box.findByRole("button", { name: new RegExp(`ООО ${who}`) }));
    expect((box.getByLabelText("Оплачено месяцев") as HTMLInputElement).value).toBe(months);
    fireEvent.click(box.getByRole("button", { name: "Отмена" }));
  }
});

it("до первой статьи сменили цену: число месяцев пересчитано", async () => {
  const waits = { ...client("c1", "Трендум"), awaits_first_article: true }, next = view();
  next.package = { ...next.package!, id: "k2" };
  const paid = [{ ...item("Мой", "c1"), amount_minor: 3_000_000 }];
  open(me(...FULL), { getReceipts: vi.fn().mockResolvedValueOnce(queue(paid, { clients: [waits] })).mockResolvedValue(queue(paid, { clients: [{ ...waits, terms: "t2", price_minor: 500_000 }] })), assignClientPackage: vi.fn().mockResolvedValue(next) });
  const box = await pay();
  fireEvent.click(await box.findByRole("button", { name: /ООО Мой/ }));
  const months = () => (box.getByLabelText("Оплачено месяцев") as HTMLInputElement).value;
  expect(months()).toBe("2");
  fireEvent.click(screen.getByRole("button", { name: "Заменить" }));
  fireEvent.click(screen.getByRole("button", { name: "Да, заменить" }));
  await box.findByText(/период предложен заново/);
  expect(months()).toBe("6");
});

it("тариф сменили после отметки: прежняя отметка не о нем, платежи и метка снова свежие", async () => {
  const next = view();
  next.package = { ...next.package!, id: "k2" };
  let later: (c: ReturnType<typeof fin>) => void = () => {};
  const getPaymentClient = vi.fn().mockResolvedValueOnce(fin("no_data")).mockResolvedValueOnce(fin("paid")).mockImplementation(() => new Promise((ok) => { later = ok; }));
  open(me("clients", "finance"), { getPaymentClient, getReceipts: vi.fn().mockResolvedValue(queue([item("А")])), assignClientPackage: vi.fn().mockResolvedValue(next) });
  const box = await pay();
  fireEvent.click(await box.findByRole("button", { name: /ООО А/ }));
  fireEvent.click(box.getByRole("button", { name: "Отметить оплату" }));
  await box.findByText(/Оплачен/, { selector: ".badge" });
  expect(box.queryByRole("listitem")).toBeNull(); // оплачено: чужие платежи свернуты
  fireEvent.click(screen.getByRole("button", { name: "Заменить" }));
  fireEvent.click(screen.getByRole("button", { name: "Да, заменить" }));
  await vi.waitFor(() => expect(getPaymentClient).toHaveBeenCalledTimes(3));
  expect(box.queryByText(/Оплачен/, { selector: ".badge" })).toBeNull(); // метка прежнего тарифа не показана как новая
  later(fin("no_data"));
  expect(await box.findByText("Ожидается оплата")).toBeTruthy();
  expect(await box.findAllByRole("listitem")).toHaveLength(1);
});

it("платежи клиента без периода: ведем на страницу оплат, а на ней самой не повторяем", async () => {
  const loose = { getPaymentClient: vi.fn().mockResolvedValue({ ...fin("no_data"), candidates: [{ id: "x" }, { id: "y" }] }) };
  open(me("clients", "finance"), loose);
  const box = await pay();
  expect((await box.findByRole("link", { name: "Указать период" })).getAttribute("href")).toBe("/admin/finance/payments/c1");
  expect(box.getByText(/без оплаченного периода: 2/)).toBeTruthy();
  cleanup();
  open(me("clients", "finance"), loose, { onManualPay: vi.fn() });
  await (await pay()).findByText("Ожидается оплата");
  expect(screen.queryByText(/без оплаченного периода/)).toBeNull();
});

it("клиента не было в очереди, потом он вернулся: начатая форма снова рабочая", async () => {
  const next = (id: string) => { const v = view(); v.package = { ...v.package!, id }; return v; };
  const full = queue([item("Мой", "c1")]);
  open(me(...FULL), { getReceipts: vi.fn().mockResolvedValueOnce(full).mockResolvedValueOnce({ ...full, items: [], clients: [] }).mockResolvedValueOnce({ ...full, clients: [] }).mockResolvedValue(full),
    assignClientPackage: vi.fn().mockResolvedValueOnce(next("k2")).mockResolvedValueOnce(next("k3")).mockResolvedValue(next("k4")) });
  const box = await pay();
  fireEvent.click(await box.findByRole("button", { name: /ООО Мой/ }));
  const swap = () => { fireEvent.click(screen.getByRole("button", { name: "Заменить" })); fireEvent.click(screen.getByRole("button", { name: "Да, заменить" })); };
  swap();
  await box.findByText(/Платежа, который вы открыли, в списке больше нет/);
  swap();
  expect(await box.findByText("Этому клиенту больше нельзя отметить оплату.")).toBeTruthy();
  swap();
  await vi.waitFor(() => expect((box.getByRole("button", { name: "Отметить оплату" }) as HTMLButtonElement).disabled).toBe(false));
});

it("клиент уже оплачен: чужие платежи свернуты, но достать их можно", async () => {
  open(me("clients", "finance"), { getPaymentClient: vi.fn().mockResolvedValue(fin("paid")), getReceipts: vi.fn().mockResolvedValue(queue([item("А"), item("Сад", "c2")])) });
  const box = await pay();
  const more = await box.findByRole("button", { name: "Платежи без клиента: 2" });
  expect(box.queryByRole("listitem")).toBeNull();
  fireEvent.click(more);
  expect(box.getAllByRole("listitem")).toHaveLength(2);
});

it("пришло в другой валюте: по рублевой цене период не считаем", async () => {
  open(me(...FULL), { getReceipts: vi.fn().mockResolvedValue(queue([{ ...item("Мой", "c1"), amount_minor: 4_500_000, currency: "USD" }])) });
  const box = await pay();
  fireEvent.click(await box.findByRole("button", { name: /ООО Мой/ }));
  expect((box.getByLabelText("По") as HTMLInputElement).value).toBe("2027-01-27");
});

it("тариф сменили при открытой форме: очередь перечитана, период посчитан по новой цене", async () => {
  const next = view("paid", {}), cheaper = { ...client("c1", "Трендум"), terms: "t2", price_minor: 500_000 };
  next.package = { ...next.package!, id: "k2" };
  const getReceipts = vi.fn().mockResolvedValueOnce(queue([item("Мой", "c1")])).mockResolvedValue(queue([item("Мой", "c1")], { clients: [cheaper] }));
  open(me(...FULL), { getReceipts, assignClientPackage: vi.fn().mockResolvedValue(next) });
  const box = await pay();
  fireEvent.click(await box.findByRole("button", { name: /ООО Мой/ }));
  fireEvent.click(screen.getByRole("button", { name: "Заменить" }));
  fireEvent.click(screen.getByRole("button", { name: "Да, заменить" }));
  expect(await box.findByText(/период предложен заново/)).toBeTruthy();
  expect(getReceipts).toHaveBeenCalledTimes(2);
  expect((box.getByLabelText("По") as HTMLInputElement).value).toBe("2027-03-27");
});

it("отказ не считается оплатой: список остается; после настоящей отметки чужие платежи свернуты", async () => {
  const assignReceipt = vi.fn().mockRejectedValueOnce(new ApiRequestError("receipt_not_open", 409)).mockResolvedValue({ id: "А", client_name: "Трендум", period_from: "2026-12-28", period_to: "2027-01-27" });
  open(me(...FULL), { assignReceipt, getReceipts: vi.fn().mockResolvedValue(queue([item("А"), item("Б")])) });
  const box = await pay();
  const mark = async () => {
    fireEvent.click(await box.findByRole("button", { name: /ООО А/ }));
    await vi.waitFor(() => expect((box.getByRole("button", { name: "Отметить оплату" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(box.getByRole("button", { name: "Отметить оплату" }));
  };
  await mark();
  expect(await box.findByText(/уже привязан или размечен/)).toBeTruthy();
  expect(box.getAllByRole("listitem")).toHaveLength(2);
  await mark();
  expect(await box.findByText(/^Оплата отмечена/)).toBeTruthy();
  expect(box.queryByRole("listitem")).toBeNull();
});

it("пока состояние перечитывается, прежняя метка на месте, чужие платежи не мелькают", async () => {
  open(me("clients", "finance"), { getPaymentClient: vi.fn().mockResolvedValueOnce(fin("no_data")).mockReturnValue(new Promise(() => {})), getReceipts: vi.fn().mockResolvedValue(queue([item("Мой", "c1"), item("А")])).mockResolvedValueOnce(queue([item("Мой", "c1"), item("А")])) });
  const box = await pay();
  await box.findByText("Ожидается оплата");
  fireEvent.click(box.getByRole("button", { name: /ООО Мой/ }));
  fireEvent.click(box.getByRole("button", { name: "Отметить оплату" }));
  await box.findByText(/^Оплата отмечена/);
  expect(box.getByText("Ожидается оплата")).toBeTruthy();
  expect(box.queryByText(/ООО А/)).toBeNull();
});

it("раздел закрыли, пока окно открыто: оплаты нет, тариф работает", async () => {
  open(me(...FULL), { getReceipts: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) });
  const box = await pay();
  await vi.waitFor(() => expect(box.queryByText(/Загружаем/)).toBeNull());
  expect(box.queryByText(/не открыт|закрыт/i)).toBeNull();
  expect(screen.getByText("Сменить тариф")).toBeTruthy();
});

it("на странице оплат «Внести вручную» открывает ее форму", async () => {
  const onManualPay = vi.fn();
  open(me("clients", "finance"), {}, { onManualPay });
  fireEvent.click(await (await pay()).findByRole("button", { name: "Внести вручную" }));
  expect(onManualPay).toHaveBeenCalled();
});

it.each<[string, Me, PackageKind, object]>([
  ["без «Поступлений»", me("clients", "service_packages"), "paid", {}], ["пробный период", me(...FULL), "trial", {}], ["бесплатно", me(...FULL), "free", {}],
  ["внутренний проект", me(...FULL), "paid", { client: { internal: true, status: null, status_changed_at: null } }],
])("%s: оплаты в окне нет, очередь не читается", async (_, who, kind, over) => {
  const api = open(who, { getClientPackage: vi.fn().mockResolvedValue(view(kind, over)) });
  await screen.findByText("Сменить тариф");
  expect(screen.queryByRole("region", { name: "Оплата" })).toBeNull();
  expect(api.getReceipts).not.toHaveBeenCalled();
});

it.each<[string, unknown, RegExp]>([
  ["платежей нет", queue([], { clients: [] }), /Платежей без клиента на счете нет/],
  ["выписку не читали", queue([], { clients: [], read_at: null }), /еще не прочитана/],
  ["сайт не клиент", queue([item("А")], { clients: [client("c2", "Сад")] }), /тестовый, внутренний или в архиве/],
])("%s: сказано словами, кнопки нет", async (_, data, text) => {
  open(me(...FULL), { getReceipts: vi.fn().mockResolvedValue(data) });
  const box = await pay();
  expect(await box.findByText(text)).toBeTruthy();
  expect(box.queryByRole("button")).toBeNull();
});

it("счет не выбран или состояние не прочиталось: тариф остается рабочим", async () => {
  open(me("clients", "finance"), { getReceipts: vi.fn().mockRejectedValue(new ApiRequestError("account_not_chosen", 409)), getPaymentClient: vi.fn().mockRejectedValue(new ApiRequestError("server_error", 500)) });
  const box = await pay();
  expect(await box.findByText("Счет Echo AI не выбран")).toBeTruthy();
  expect(await box.findByText(/узнать не удалось/)).toBeTruthy();
  expect(screen.getByText("Сменить тариф")).toBeTruthy();
});
