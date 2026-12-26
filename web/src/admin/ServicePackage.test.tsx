import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { normalizePackageView } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me, type ServicePlan } from "../api/types";
import { SessionProvider } from "../auth/session";
import ServicePackagePanel, { packageErrorText, Tariffs, todayMsk } from "./ServicePackage";

const plans: ServicePlan[] = [
  { id: "p1", title: "Старт", articles_per_month: 10, term_months: 3, price_minor: 1_230_000, active: true },
  { id: "p2", title: "Старый", articles_per_month: 5, term_months: 1, price_minor: null, active: false },
];
const empty = normalizePackageView({ plans });
const assigned = normalizePackageView({
  plans,
  package: { id: "k", title: "Старт", articles_per_month: 10, term_months: 3, started_on: "2026-12-01", opening_balance: 4, closed: false, closed_reason: null, plan_id: "p1" },
  ends_on: "2027-02-28",
  months: [],
  totals: { paid: 30, opening_balance: 4, obligation: 34, published: 0, published_in_term: 0, remaining: 34 },
  previous: [{ id: "o", title: "Старый", articles_per_month: 5, term_months: 1, started_on: "2026-10-01", opening_balance: 0, closed: true, closed_reason: "replaced", closed_at: "2026-12-01T10:00:00Z" }],
});

function panel(over: Record<string, unknown> = {}, onChanged?: () => void): Record<string, ReturnType<typeof vi.fn>> {
  const api = {
    getClientPackage: vi.fn().mockResolvedValue(empty),
    assignClientPackage: vi.fn().mockResolvedValue(assigned),
    endClientPackage: vi.fn().mockResolvedValue(empty),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <MemoryRouter><ServicePackagePanel clientId="c1" name="Магазин" onClose={() => {}} onChanged={onChanged} /></MemoryRouter>
    </ApiProvider>,
  );
  return api;
}

const manager: Me = {
  user: { id: "u", display_name: "Менеджер", yandex_login: "m", email: null, yandex_linked: true }, client: { id: "c", name: "К", slug: "k" },
  platform_role: "admin", membership_role: "owner", admin_sections: ["clients", "service_packages", "tariffs"], connections: [], site: null,
};

describe("Тариф клиента (админка)", () => {
  it.each([["назначения", {}, "Назначить"], ["активации", { pending_activation: { invite_id: "i1", plan_title: "Старт", plan_active: true, kind: "paid", term_months: 6, trial_days: null, price_minor: 1_230_000, registered_at: null } }, "Активировать с сегодняшнего дня"]] as const)(
    "менеджер без «Финансов» после %s: оплату отметит другой, список тарифов открыт", async (_, extra, button) => {
      const view = normalizePackageView({ plans: [plans[0]], ...extra });
      const api = { me: vi.fn().mockResolvedValue(manager), getClientPackage: vi.fn().mockResolvedValue(view), assignClientPackage: vi.fn().mockResolvedValue(assigned), activateClientPackage: vi.fn().mockResolvedValue(assigned) };
      render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><ServicePackagePanel clientId="c1" name="Магазин" onClose={() => {}} /></MemoryRouter></SessionProvider></ApiProvider>);
      expect((await screen.findByRole("link", { name: "Список тарифов и цены" })).getAttribute("href")).toBe("/admin/finance/tariffs");
      expect(screen.getByText("Приостановить обслуживание")).toBeTruthy();
      expect(screen.queryByText(/нутренн/)).toBeNull(); // отметку «Внутренний проект» ставит только суперадмин
      await userEvent.click(screen.getByRole("button", { name: button }));
      expect(await screen.findByText(/^Тариф (назначен|активирован).*Оплату отметит сотрудник с доступом к финансам\.$/)).toBeTruthy();
      cleanup();
    });

  it("тариф из приглашения ждет активации: условия и кнопка «Активировать» (решение 945, п. 7)", async () => {
    const waiting = normalizePackageView({
      plans,
      pending_activation: { invite_id: "i1", plan_title: "Старт", plan_active: true, kind: "paid", term_months: 6, trial_days: null, price_minor: 1_230_000, registered_at: "2026-12-18T10:00:00Z" },
    });
    const api = panel({ getClientPackage: vi.fn().mockResolvedValue(waiting), activateClientPackage: vi.fn().mockResolvedValue(assigned) });
    expect(await screen.findByText(/Тариф ждет активации: Старт, платный, 12\s300 ₽ в месяц, 6 мес\./)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Активировать с сегодняшнего дня" }));
    expect(api.activateClientPackage).toHaveBeenCalledWith("c1");
    expect(await screen.findByText(/Тариф активирован с сегодняшнего дня/)).toBeTruthy();
    expect(screen.queryByText(/Тариф ждет активации/)).toBeNull();
  });

  it("внутреннему клиенту платный тариф из приглашения кнопкой не активируется", async () => {
    const waiting = normalizePackageView({
      plans,
      client: { internal: true, status: null, status_changed_at: null },
      pending_activation: { invite_id: "i1", plan_title: "Старт", plan_active: true, kind: "paid", term_months: 3, trial_days: null, price_minor: null, registered_at: null },
    });
    panel({ getClientPackage: vi.fn().mockResolvedValue(waiting) });
    expect(await screen.findByText(/отмечен внутренним проектом/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Активировать с сегодняшнего дня" })).toBeNull();
  });

  it("выключенный тариф из приглашения не активируется кнопкой", async () => {
    const waiting = normalizePackageView({
      plans,
      pending_activation: { invite_id: "i1", plan_title: "Старый", plan_active: false, kind: "trial", term_months: null, trial_days: 14, registered_at: null },
    });
    panel({ getClientPackage: vi.fn().mockResolvedValue(waiting) });
    expect(await screen.findByText(/Тариф ждет активации: Старый, пробный период, 14 дн\./)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Активировать с сегодняшнего дня" })).toBeNull();
  });

  it("предлагает только включенные тарифы и назначает с датой", async () => {
    const api = panel();
    const list = await screen.findByRole("group", { name: "Выберите тариф" });
    expect(within(list).getAllByRole("radio").map((r) => r.parentElement!.textContent!.replace(/\s/g, " "))).toEqual(["Старт10 статей в месяц3 месяца12 300 ₽ в месяц"]);
    const date = screen.getByLabelText(/Дата начала/);
    await userEvent.clear(date);
    await userEvent.type(date, "2026-12-01");
    await userEvent.click(screen.getByRole("button", { name: "Назначить" }));
    expect(api.assignClientPackage).toHaveBeenCalledWith("c1", { plan_id: "p1", started_on: "2026-12-01", carry_over: true, kind: "paid" });
    expect(await screen.findByText(/Тариф назначен\. Оплату отметьте/)).toBeTruthy();
    expect(screen.getByText(/Перенесено при назначении: 4/)).toBeTruthy();
    expect(screen.getByText(/, срок до /).textContent).toMatch(/мес\. Начало/); // одна точка, а не «мес.. Начало»
    expect(screen.getByText(/Старый: 5 в месяц, 1 мес\., начало .*заменен другим/)).toBeTruthy();
  });

  it.each([
    ["идет", {}, "paid", 34, "34 статьи"],
    ["еще не начался: весь объем", {}, "paid", null, "34 статьи"],
    ["ждет первой статьи: только принесенное раньше", { awaits_first_article: true }, "paid", 34, "4 статьи"],
    ["бесплатный на платный: подарок не переносится", { kind: "free" }, "paid", 34, "4 статьи"],
    ["бесплатный на бесплатный", { kind: "free" }, "free", 34, "34 статьи"],
  ])("замена называет, сколько статей перенесется (№1206, замечание 45): %s", async (_name, over, kind, remaining, want) => {
    const view = { ...assigned, client: { ...assigned.client, internal: kind === "free" }, package: { ...assigned.package!, ...over }, totals: { ...assigned.totals!, remaining } } as typeof assigned;
    panel({ getClientPackage: vi.fn().mockResolvedValue(view) });
    expect(await screen.findByLabelText(`Перенести остаток прежнего тарифа в новый: ${want}`)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Заменить" }));
    expect(screen.getByText(new RegExp(`в новый перенесется ${want}`))).toBeTruthy();
  });

  it("перенос считается на выбранную дату начала: вышедшее с нее считает новый тариф", async () => {
    // первая статья вышла раньше, вторая в день начала (сегодня по Москве), третья из будущего относительно выбранной даты
    const today = new Date(Date.now() + 3 * 3600_000).toISOString().slice(0, 10);
    const view = normalizePackageView({ ...assigned, package: { ...assigned.package!, started_on: "2026-01-01" }, totals: { ...assigned.totals!, published: 3, remaining: 31, published_days: ["2026-01-05", "2026-01-10", today] } });
    panel({ getClientPackage: vi.fn().mockResolvedValue(view) });
    const box = (n: string) => screen.findByLabelText(`Перенести остаток прежнего тарифа в новый: ${n}`);
    expect(await box("32 статьи")).toBeTruthy(); // сегодняшняя не вычтена
    fireEvent.change(document.querySelector<HTMLInputElement>("#pkg-start-c1")!, { target: { value: "2026-01-10" } });
    expect(await box("33 статьи")).toBeTruthy();
  });

  it("вышло больше, чем должны: перенос ноль, а не минус; две статьи одного дня считаются обе", async () => {
    const days = (n: number) => Array<string>(n).fill("2026-01-05");
    const view = (n: number) => normalizePackageView({ ...assigned, package: { ...assigned.package!, started_on: "2026-01-01" }, totals: { ...assigned.totals!, published: n, published_days: days(n) } });
    panel({ getClientPackage: vi.fn().mockResolvedValue(view(2)) });
    expect(await screen.findByLabelText("Перенести остаток прежнего тарифа в новый: 32 статьи")).toBeTruthy();
    cleanup();
    panel({ getClientPackage: vi.fn().mockResolvedValue(view(40)) });
    expect(await screen.findByLabelText("Перенести остаток прежнего тарифа в новый: 0 статей")).toBeTruthy();
  });

  it("замена: можно не переносить остаток; снятие вызывает endClientPackage", async () => {
    const api = panel({ getClientPackage: vi.fn().mockResolvedValue(assigned) });
    await userEvent.click(await screen.findByLabelText("Перенести остаток прежнего тарифа в новый: 34 статьи"));
    await userEvent.click(screen.getByRole("button", { name: "Заменить" }));
    expect(api.assignClientPackage).not.toHaveBeenCalled(); // первое нажатие только спрашивает
    expect(screen.getByText(/остаток не переносится/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Да, заменить" }));
    expect(api.assignClientPackage).toHaveBeenCalledWith("c1", expect.objectContaining({ carry_over: false }));
    await userEvent.click(await screen.findByRole("button", { name: "Снять тариф" }));
    expect(api.endClientPackage).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Да, снять тариф" }));
    expect(api.endClientPackage).toHaveBeenCalledWith("c1");
    expect(await screen.findByText("Тариф снят.")).toBeTruthy();
  });

  it("два тарифа: сам не выбран ни один, условия видны до нажатия, после назначения окно сообщает наружу", async () => {
    const two = normalizePackageView({ plans: [plans[0], { ...plans[1], active: true }] });
    const onChanged = vi.fn();
    const api = panel({ getClientPackage: vi.fn().mockResolvedValue(two) }, onChanged);
    const go = await screen.findByRole("button", { name: "Назначить" }) as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    await userEvent.click(screen.getByRole("radio", { name: /^Старый/ }));
    expect(screen.getByText(/^Условия: платный, цена не задана, 1 мес\., начало /)).toBeTruthy();
    await userEvent.click(go);
    expect(api.assignClientPackage).toHaveBeenCalledWith("c1", expect.objectContaining({ plan_id: "p2", kind: "paid" }));
    await screen.findByText(/Тариф назначен\./);
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("у клиента с тарифом отмечен его тариф, а выбор другого сбрасывает вопрос о замене", async () => {
    const view = { ...assigned, plans: [{ ...plans[1], active: true }, plans[0]] } as typeof assigned;
    const api = panel({ getClientPackage: vi.fn().mockResolvedValue(view) });
    expect((await screen.findByRole("radio", { name: /^Старт/ }) as HTMLInputElement).checked).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Заменить" }));
    await userEvent.click(screen.getByRole("radio", { name: /^Старый/ }));
    expect(screen.queryByRole("button", { name: "Да, заменить" })).toBeNull();
    expect(api.assignClientPackage).not.toHaveBeenCalled();
  });

  it("тариф назначили в другом окне: чужое назначение не заменяется молча, показано, что есть", async () => {
    const api = panel({ getClientPackage: vi.fn().mockResolvedValueOnce(empty).mockResolvedValue(assigned) });
    await userEvent.click(await screen.findByRole("button", { name: "Назначить" }));
    expect(await screen.findByText(/тариф клиента уже поменялся/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Заменить" })).toBeTruthy();
    expect(api.assignClientPackage).not.toHaveBeenCalled();
  });

  it("тариф сменили в другом окне: замена не закрывает чужой, а показывает его и спрашивает заново", async () => {
    const other = { ...assigned, package: { ...assigned.package!, id: "k2", title: "Рост" } } as typeof assigned;
    const onChanged = vi.fn();
    const api = panel({ getClientPackage: vi.fn().mockResolvedValueOnce(assigned).mockResolvedValue(other) }, onChanged);
    await userEvent.click(await screen.findByRole("button", { name: "Заменить" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, заменить" }));
    expect(await screen.findByText(/тариф клиента уже поменялся/)).toBeTruthy();
    expect(screen.getByText(/^Рост/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Да, заменить" })).toBeNull();
    expect(api.assignClientPackage).not.toHaveBeenCalled();
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("ответ на назначение потерялся: окно показывает, что сохранилось, и сообщает наружу", async () => {
    const onChanged = vi.fn();
    panel({
      getClientPackage: vi.fn().mockResolvedValueOnce(empty).mockResolvedValueOnce(empty).mockResolvedValue(assigned),
      assignClientPackage: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)),
    }, onChanged);
    await userEvent.click(await screen.findByRole("button", { name: "Назначить" }));
    expect(await screen.findByText(/Ниже показано, что сохранилось\./)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Заменить" })).toBeTruthy(); // повтор уже спросит о замене
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("продление после потерянного ответа: срок уже сдвинулся, второй раз не уходит", async () => {
    const longer = { ...assigned, ends_on: "2027-03-28", package: { ...assigned.package!, ends_on: "2027-03-28" } } as typeof assigned;
    const api = panel({
      getClientPackage: vi.fn().mockResolvedValueOnce(assigned).mockResolvedValueOnce(assigned).mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue(longer),
      extendClientPackage: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Продлить" }));
    await waitFor(() => expect(api.getClientPackage).toHaveBeenCalledTimes(3)); // перечитать после обрыва тоже не вышло
    await userEvent.click(screen.getByRole("button", { name: "Продлить" }));
    expect(await screen.findByText(/тариф клиента уже поменялся/)).toBeTruthy();
    expect(screen.getByText(/срок до 28\.03\.2027/)).toBeTruthy();
    expect(api.extendClientPackage).toHaveBeenCalledTimes(1);
  });

  it("тариф поправили в справочнике, пока окно открыто: по старой цене на экране не назначает", async () => {
    const dearer = normalizePackageView({ plans: [{ ...plans[0], price_minor: 2_000_000 }, plans[1]] });
    const api = panel({ getClientPackage: vi.fn().mockResolvedValueOnce(empty).mockResolvedValue(dearer) });
    const note = await screen.findByLabelText(/Индивидуальные условия/) as HTMLInputElement;
    await userEvent.type(note, "скидка");
    await userEvent.click(screen.getByRole("button", { name: "Назначить" }));
    expect(await screen.findByText(/тариф поменяли в списке тарифов/)).toBeTruthy();
    expect(screen.getByText(/^Условия: платный, 20\s000 ₽ в месяц/)).toBeTruthy();
    expect(api.assignClientPackage).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Назначить" }));
    expect(api.assignClientPackage).toHaveBeenCalledWith("c1", expect.objectContaining({ note: "скидка" }));
    await screen.findByText(/Тариф назначен\./);
    expect((screen.getByLabelText(/Индивидуальные условия/) as HTMLInputElement).value).toBe(""); // в следующий тариф не перейдет
  });

  it("двойное нажатие на «Заменить» и «Снять тариф» только спрашивает; правка условий сбрасывает вопрос", async () => {
    const api = panel({ getClientPackage: vi.fn().mockResolvedValue(assigned) });
    await userEvent.dblClick(await screen.findByRole("button", { name: "Снять тариф" }));
    await userEvent.dblClick(screen.getByRole("button", { name: "Заменить" }));
    expect(screen.getByRole("button", { name: "Да, заменить" })).toBeTruthy();
    await userEvent.click(screen.getByLabelText("Бесплатно"));
    expect(screen.queryByRole("button", { name: "Да, заменить" })).toBeNull();
    expect(api.assignClientPackage).not.toHaveBeenCalled();
    expect(api.endClientPackage).not.toHaveBeenCalled();
  });

  it("двойное нажатие на «Назначить» отправляет один запрос", async () => {
    const api = panel({ assignClientPackage: vi.fn(() => new Promise(() => {})) });
    await userEvent.dblClick(await screen.findByRole("button", { name: "Назначить" }));
    await waitFor(() => expect(api.assignClientPackage).toHaveBeenCalledTimes(1));
    expect(api.getClientPackage).toHaveBeenCalledTimes(2); // открытие и одна сверка
  });

  it("срок с первой статьи: дата, набранная до возврата к «Платный», в запрос не идет", async () => {
    const api = panel({ getClientPackage: vi.fn().mockResolvedValue({ ...empty, starts_with_article: true }) });
    await userEvent.click(await screen.findByLabelText("Пробный период"));
    fireEvent.change(screen.getByLabelText(/Дата начала/), { target: { value: "2027-02-20" } });
    await userEvent.click(screen.getByLabelText("Платный"));
    expect(screen.getByText(/срок начнется с первой статьи/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Назначить" }));
    await waitFor(() => expect(api.assignClientPackage).toHaveBeenCalledWith("c1", expect.objectContaining({ started_on: todayMsk() })));
  });

  it("другой тариф не получает цену и срок прежнего; последний день и условия уходят в запрос", async () => {
    const two = normalizePackageView({ plans: [plans[0], { ...plans[1], active: true }] });
    const api = panel({ getClientPackage: vi.fn().mockResolvedValue(two) });
    await userEvent.click(await screen.findByRole("radio", { name: /^Старт/ }));
    fireEvent.change(screen.getByLabelText(/Стоимость в месяц/), { target: { value: "500" } });
    fireEvent.change(screen.getByLabelText("Срок, мес."), { target: { value: "9" } });
    await userEvent.click(screen.getByRole("radio", { name: /^Старый/ }));
    expect(screen.getByText(/^Условия: платный, цена не задана, 1 мес\./)).toBeTruthy();
    await userEvent.click(screen.getByLabelText("Срок до даты"));
    fireEvent.change(screen.getByLabelText("Последний день"), { target: { value: "2027-06-30" } });
    await userEvent.type(screen.getByLabelText(/Индивидуальные условия/), "скидка");
    await userEvent.click(screen.getByRole("button", { name: "Назначить" }));
    await waitFor(() => expect(api.assignClientPackage).toHaveBeenCalledWith("c1", { plan_id: "p2", started_on: todayMsk(), carry_over: true, kind: "paid", ends_on: "2027-06-30", note: "скидка" }));
  });

  it("отказ при смене обслуживания причину не стирает, наружу не сообщает", async () => {
    const onChanged = vi.fn();
    panel({ setClientService: vi.fn().mockRejectedValue(new ApiRequestError("status_suspended", 409)) }, onChanged);
    const why = await screen.findByLabelText("Причина") as HTMLInputElement;
    await userEvent.type(why, "отпуск");
    await userEvent.click(screen.getByRole("button", { name: "Приостановить" }));
    expect(await screen.findByText("Обслуживание уже приостановлено.")).toBeTruthy();
    expect(why.value).toBe("отпуск");
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("отказ сервера словами; закрытый раздел говорит про права", async () => {
    panel({ assignClientPackage: vi.fn().mockRejectedValue(new ApiRequestError("bad_start", 422)) });
    await userEvent.click(await screen.findByRole("button", { name: "Назначить" }));
    expect(await screen.findByText(/Дата начала: ГГГГ-ММ-ДД/)).toBeTruthy();
    expect(packageErrorText(new ApiRequestError("section_closed", 403))).toMatch(/раздел/i);
    expect(packageErrorText(new ApiRequestError("plan_inactive", 409))).toMatch(/в архиве/);
  });

  it("без тарифов в справочнике кнопки назначения нет смысла", async () => {
    panel({ getClientPackage: vi.fn().mockResolvedValue(normalizePackageView({ plans: [plans[1]] })) });
    expect(await screen.findByText(/Нет тарифов для выбора/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Назначить" }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("Тариф клиента: решение 945", () => {
  it("индивидуальная цена, срок месяцами и пробный период с последним днем", async () => {
    const api = panel();
    const priceInput = await screen.findByLabelText(/Стоимость в месяц/);
    expect((priceInput as HTMLInputElement).value).toBe("12300"); // подставлена цена тарифа
    await userEvent.clear(priceInput);
    await userEvent.type(priceInput, "30000");
    const term = screen.getByLabelText("Срок, мес.");
    await userEvent.clear(term);
    await userEvent.type(term, "12");
    await userEvent.click(screen.getByRole("button", { name: "Назначить" }));
    expect(api.assignClientPackage).toHaveBeenLastCalledWith("c1", expect.objectContaining({ kind: "paid", price_minor: 3_000_000, months: 12 }));
    await userEvent.click(screen.getByLabelText("Пробный период"));
    expect(screen.queryByLabelText(/Стоимость в месяц/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /Заменить|Назначить/ }));
    await userEvent.click(screen.getByRole("button", { name: /Да, заменить|Назначить/ }));
    expect(await screen.findByText(/укажите последний день/)).toBeTruthy();
  });

  it("продление, приостановка с причиной, предложение продлить на дни паузы, история", async () => {
    const suspended = normalizePackageView({ ...JSON.parse(JSON.stringify({ plans })), package: { id: "k", title: "Старт", articles_per_month: 10, term_months: 3, started_on: "2026-12-01", ends_on: "2027-02-28", kind: "paid", price_minor: 1_230_000, opening_balance: 0, closed: false, closed_reason: null, plan_id: "p1" }, ends_on: "2027-02-28", client: { internal: false, status: "suspended", status_changed_at: null } });
    const resumed = { ...suspended, client: { internal: false, status: null, status_changed_at: null }, paused_days: 5 };
    const api = panel({
      getClientPackage: vi.fn().mockResolvedValue(suspended),
      extendClientPackage: vi.fn().mockResolvedValueOnce(suspended).mockResolvedValue(resumed),
      setClientService: vi.fn().mockResolvedValue(resumed),
      getClientPackageChanges: vi.fn().mockResolvedValue([{ id: "e1", action: "suspend", at: "2026-12-18T10:00:00Z", detail: { title: "Старт", kind: "paid", price_minor: 1_230_000 }, reason: "пауза", actor: "Анна" }]),
    });
    expect(await screen.findByText(/Стоимость в месяц: 12\s300 ₽/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Продлить" }));
    expect(api.extendClientPackage).toHaveBeenCalledWith("c1", { months: 1 });
    expect((screen.getByRole("button", { name: "Возобновить" }) as HTMLButtonElement).disabled).toBe(true); // без причины
    await userEvent.type(screen.getByLabelText("Причина"), "оплатил");
    await userEvent.click(screen.getByRole("button", { name: "Возобновить" }));
    expect(api.setClientService).toHaveBeenCalledWith("c1", "resume", "оплатил");
    await userEvent.click(await screen.findByRole("button", { name: "Продлить на 5 дн." }));
    expect(api.extendClientPackage).toHaveBeenLastCalledWith("c1", expect.objectContaining({ days: 5 }));
    await userEvent.click(screen.getByRole("button", { name: "Показать историю" }));
    expect(await screen.findByText(/Обслуживание приостановлено, Старт.*12\s300 ₽ в месяц\. Причина: пауза \(Анна\)/)).toBeTruthy();
  });
});

describe("Справочник тарифов", () => {
  it("создает тариф с проверкой чисел и переключает состояние", async () => {
    const api = {
      listTariffs: vi.fn().mockResolvedValue(plans),
      createTariff: vi.fn().mockResolvedValue([...plans, { id: "p3", title: "Рост", articles_per_month: 30, term_months: 1, price_minor: null, active: true }]),
      updateTariff: vi.fn().mockResolvedValue([{ ...plans[0], active: false }, plans[1]]),
    };
    render(
      <ApiProvider api={api as unknown as Api}>
        <Tariffs />
      </ApiProvider>,
    );
    await userEvent.type(await screen.findByLabelText("Название"), "Рост");
    const per = screen.getByLabelText("Статей в месяц");
    await userEvent.clear(per);
    await userEvent.type(per, "99");
    await userEvent.click(screen.getByRole("button", { name: "Добавить" }));
    expect(await screen.findByText(/от 1 до 60/)).toBeTruthy();
    expect(api.createTariff).not.toHaveBeenCalled();
    await userEvent.clear(per);
    await userEvent.type(per, "30");
    await userEvent.click(screen.getByRole("button", { name: "Добавить" }));
    expect(api.createTariff).toHaveBeenCalledWith({ title: "Рост", articles_per_month: 30, term_months: 1 });
    expect(await screen.findByText("Рост")).toBeTruthy();
    await userEvent.click(screen.getAllByRole("button", { name: "В архив" })[0]);
    expect(api.updateTariff).toHaveBeenCalledWith("p1", { active: false });
    expect(await screen.findByText(/^Архив: \d/)).toBeTruthy();
  });

  it("все тарифы в архиве: так и сказано, а не «тарифов нет»", async () => {
    const api = { listTariffs: vi.fn().mockResolvedValue([{ ...plans[0], active: false }]) };
    render(
      <ApiProvider api={api as unknown as Api}>
        <Tariffs />
      </ApiProvider>,
    );
    expect(await screen.findByText(/Включенных тарифов нет: добавьте новый ниже или верните из архива/)).toBeTruthy();
  });

  it("меняет цену существующего тарифа на месте, без нового названия", async () => {
    const api = {
      listTariffs: vi.fn().mockResolvedValue([{ id: "p9", title: "3 месяца", articles_per_month: 30, term_months: 3, price_minor: null, active: true }]),
      updateTariff: vi.fn().mockResolvedValue([{ id: "p9", title: "3 месяца", articles_per_month: 30, term_months: 3, price_minor: 1_230_000, active: true }]),
    };
    render(
      <ApiProvider api={api as unknown as Api}>
        <Tariffs />
      </ApiProvider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Цена не задана, добавьте" }));
    await userEvent.type(screen.getByLabelText("Цена за месяц у тарифа, ₽"), "12300");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    expect(api.updateTariff).toHaveBeenCalledWith("p9", { price_minor: 1_230_000 });
    expect(await screen.findByText(/12\s300 ₽/)).toBeTruthy();
  });
});
