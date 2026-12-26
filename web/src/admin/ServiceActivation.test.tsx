import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { SessionProvider } from "../auth/session";
import { ApiRequestError, type Api, type ServiceActivation, type ServicePackageView } from "../api/types";
import ServiceActivationPanel, { serviceErrorText } from "./ServiceActivation";

const tariff: ServicePackageView = {
  package: { id: "k1", title: "Ежедневный", kind: "paid", articles_per_month: 30, term_months: 3, started_on: "2026-12-01", ends_on: "2027-02-28" },
  plans: [{ id: "p1", title: "Ежедневный", articles_per_month: 30, term_months: 3, active: true }],
};
const activation: ServiceActivation = {
  site_id: null, package_id: "k1", enabled: false, eligible: true, reason: null,
  sites: [{ id: "s1", url: "https://one.example" }, { id: "s2", url: "https://two.example" }],
};

function panel(over: Record<string, unknown> = {}) {
  const api = {
    getServicePackage: vi.fn().mockResolvedValue(tariff),
    getServiceActivation: vi.fn().mockResolvedValue(activation),
    setServicePackage: vi.fn().mockResolvedValue(tariff),
    setServiceActivation: vi.fn().mockResolvedValue(activation),
    ...over,
  };
  render(<ApiProvider api={api as unknown as Api}><ServiceActivationPanel clientId="c1" name="Клиент" onClose={() => {}} /></ApiProvider>);
  return api;
}

describe("Обслуживание сайта", () => {
  it.each([
    ["payment_required", "Для публикации нужна подтвержденная оплата за текущий период."],
    ["paid_package_required", "Нужен действующий платный тариф, у внутреннего проекта бесплатный."],
    ["service_hold", "Обслуживание приостановлено. Сначала возобновите его."],
    ["site_not_found", "Сайт у этого клиента не подключен."],
    ["publishing_paused", "Публикации стоят на паузе. Сначала снимите паузу."],
    ["package_ended", "Срок тарифа закончился. Назначьте действующий пакет."],
    ["client_decides", "Клиент вошел в кабинет: включить автопубликацию может только он, в «Статьях»."],
    ["site_changed", "Адрес сайта изменился. Проверьте адрес, затем выключите и снова включите автопубликацию."],
    ["package_changed", "Тариф уже изменен другим сотрудником. Обновите карточку."],
    ["assignment_changed", "Тариф уже изменен другим сотрудником. Обновите карточку."],
    ["package_unchanged", "Этот тариф уже назначен."],
    ["bad_start", "Проверьте дату начала тарифа."],
    ["plan_not_found", "Тариф не найден. Обновите список."],
    ["plan_inactive", "Тариф в архиве. Выберите действующий тариф."],
    ["internal_free_only", "Для внутреннего проекта доступен только бесплатный тариф."],
    ["not_found", "Клиент не найден. Вернитесь к списку клиентов."],
  ])("объясняет код %s", (code, message) => {
    expect(serviceErrorText(new ApiRequestError(code, 409))).toBe(message);
  });

  it("показывает единственный сайт без списка выбора", async () => {
    panel({ getServiceActivation: vi.fn().mockResolvedValue({ ...activation, sites: [activation.sites[0]] }) });
    expect(await screen.findByText("Сайт клиента: https://one.example")).toBeTruthy();
    expect(screen.queryByLabelText("Сайт клиента")).toBeNull();
  });

  it("требует выбрать сайт и передает его адрес вместе с пакетом", async () => {
    const api = panel();
    const button = await screen.findByRole("button", { name: "Включить автопубликацию" });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    await userEvent.selectOptions(screen.getByLabelText("Сайт клиента"), "s2");
    await userEvent.click(button);
    expect(api.setServiceActivation).toHaveBeenCalledWith("c1", { site_id: "s2", site_url: "https://two.example", package_id: "k1", enabled: true });
    expect(await screen.findByText("Автопубликация включена.")).toBeTruthy();
  });

  it("до первой статьи дату не спрашивает и условных дат не показывает", async () => {
    const waiting = { ...tariff, starts_with_article: true, package: { ...tariff.package!, awaits_first_article: true } };
    const api = panel({ getServicePackage: vi.fn().mockResolvedValue(waiting) });
    expect(await screen.findAllByText(/Срок начнется в день выхода первой статьи/)).toHaveLength(2);
    expect(screen.queryByLabelText("Дата начала")).toBeNull();
    expect(screen.queryByText(/01\.12\.2026|остаток оплаченных статей/)).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("Тариф"), "p1");
    await userEvent.click(screen.getByRole("button", { name: "Назначить тариф" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, заменить тариф" }));
    expect(api.setServicePackage).toHaveBeenCalledWith("c1", expect.objectContaining({ plan_id: "p1", started_on: expect.stringMatching(/^\d{4}-\d\d-\d\d$/) }));
  });

  it("без оплаты не включает публикацию", async () => {
    panel({ getServiceActivation: vi.fn().mockResolvedValue({ ...activation, eligible: false, reason: "payment_required" }) });
    await userEvent.selectOptions(await screen.findByLabelText("Сайт клиента"), "s1");
    expect(screen.getByText("Для публикации нужна подтвержденная оплата за текущий период.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Включить автопубликацию" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("позволяет выключить разрешение при ожидании оплаты", async () => {
    const api = panel({ getServiceActivation: vi.fn().mockResolvedValue({ ...activation, site_id: "s2", enabled: true, eligible: false, reason: "payment_required" }) });
    expect(await screen.findByText("Автопубликация ждет условий")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Выключить автопубликацию" }));
    expect(api.setServiceActivation).toHaveBeenCalledWith("c1", { site_id: "s2", site_url: "https://two.example", package_id: "k1", enabled: false });
  });

  it("заменяет пакет после подтверждения и передает дату", async () => {
    const api = panel();
    await userEvent.selectOptions(await screen.findByLabelText("Тариф"), "p1");
    const date = screen.getByLabelText("Дата начала");
    await userEvent.clear(date);
    await userEvent.type(date, "2026-12-20");
    await userEvent.click(screen.getByRole("button", { name: "Назначить тариф" }));
    expect(api.setServicePackage).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Да, заменить тариф" }));
    expect(api.setServicePackage).toHaveBeenCalledWith("c1", { expected_package_id: "k1", plan_id: "p1", started_on: "2026-12-20", carry_over: true });
  });

  it("при требовании свежего входа показывает форму подтверждения", async () => {
    panel({ setServiceActivation: vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403)) });
    await userEvent.selectOptions(await screen.findByLabelText("Сайт клиента"), "s1");
    await userEvent.click(screen.getByRole("button", { name: "Включить автопубликацию" }));
    await waitFor(() => expect(screen.getByText("Для изменений подтвердите вход кодом из приложения.")).toBeTruthy());
  });

  it("без приложения предлагает новый вход без кода", async () => {
    const api = {
      me: vi.fn().mockResolvedValue({ admin_mfa: "off", client: { id: "c1" }, user: { id: "u1" } }),
      getServicePackage: vi.fn().mockResolvedValue(tariff),
      getServiceActivation: vi.fn().mockResolvedValue(activation),
      setServiceActivation: vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403)),
    };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><ServiceActivationPanel clientId="c1" name="Клиент" onClose={() => {}} /></SessionProvider></ApiProvider>);
    await userEvent.selectOptions(await screen.findByLabelText("Сайт клиента"), "s1");
    await userEvent.click(screen.getByRole("button", { name: "Включить автопубликацию" }));
    expect(await screen.findByRole("button", { name: "Войти заново" })).toBeTruthy();
    expect(screen.getByText(/нужен вход не старше 10 минут/)).toBeTruthy();
    expect(screen.queryByLabelText("Код из приложения")).toBeNull();
  });

  it("при включенном режиме тариф можно заменить, режим не передается", async () => {
    const api = panel({ getServiceActivation: vi.fn().mockResolvedValue({ ...activation, site_id: "s1", enabled: true, by_default: true }) });
    expect(await screen.findByText("Автопубликация включена")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Включить автопубликацию" })).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("Тариф"), "p1");
    await userEvent.click(screen.getByRole("button", { name: "Назначить тариф" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, заменить тариф" }));
    expect(api.setServicePackage.mock.calls[0][1]).not.toHaveProperty("auto_publish");
  });

  it("сбрасывает подтверждение замены при смене тарифа", async () => {
    const api = panel();
    await userEvent.selectOptions(await screen.findByLabelText("Тариф"), "p1");
    await userEvent.click(screen.getByRole("button", { name: "Назначить тариф" }));
    await userEvent.selectOptions(screen.getByLabelText("Тариф"), "");
    expect(screen.queryByRole("button", { name: "Да, заменить тариф" })).toBeNull();
    expect(api.setServicePackage).not.toHaveBeenCalled();
  });

  it("переезд с выключенным режимом: объясняет, кто включает режим", async () => {
    panel({ getServiceActivation: vi.fn().mockResolvedValue({ ...activation, site_id: "s1", sites: [activation.sites[0]], earlier_client: true }) });
    expect(await screen.findByText(/в прежнем проекте статьи согласовал клиент/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Включить автопубликацию" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("после смены адреса просит проверить его и включить режим", async () => {
    panel({ getServiceActivation: vi.fn().mockResolvedValue({ ...activation, site_id: "s1", sites: [activation.sites[0]], by_default: true, site_changed: true }) });
    expect(await screen.findByText("Адрес сайта изменился. Проверьте адрес и включите автопубликацию.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Включить автопубликацию" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("клиент вошел в кабинет: выключенную автопубликацию включает он, сотруднику кнопки нет", async () => {
    panel({ getServiceActivation: vi.fn().mockResolvedValue({ ...activation, site_id: "s1", client_decides: true }) });
    expect(await screen.findByText(/Включить автопубликацию может только он, в «Статьях»/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /втопубликацию|Подтвердить адрес/ })).toBeNull();
  });

  it("клиент вошел, а адрес сменили: сотрудник подтверждает адрес, режим остается выключенным", async () => {
    const api = panel({ getServiceActivation: vi.fn().mockResolvedValue({ ...activation, sites: [activation.sites[0]], site_id: "s1", client_decides: true, site_changed: true }) });
    await userEvent.click(await screen.findByRole("button", { name: "Подтвердить адрес сайта" }));
    expect(api.setServiceActivation).toHaveBeenCalledWith("c1", { site_id: "s1", site_url: "https://one.example", package_id: "k1", enabled: false });
    expect(await screen.findByText("Адрес подтвержден.")).toBeTruthy();
  });

  it("клиент вошел, режим включен, а адрес сменили: сотрудник подтверждает адрес, не выключая режим", async () => {
    const api = panel({ getServiceActivation: vi.fn().mockResolvedValue({ ...activation, sites: [activation.sites[0]], site_id: "s1", enabled: true, eligible: false, reason: "site_changed", site_changed: true, confirm_address: true }) });
    await screen.findByText(/не выключая автопубликацию: выключенную сможет включить только клиент/);
    expect(screen.queryByText(/выключите и снова включите/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить адрес сайта" }));
    expect(api.setServiceActivation).toHaveBeenCalledWith("c1", { site_id: "s1", site_url: "https://one.example", package_id: "k1", enabled: true });
  });
});
