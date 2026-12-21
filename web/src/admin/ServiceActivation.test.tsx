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
    ["paid_package_required", "Назначьте платный тариф перед включением публикации."],
    ["service_hold", "Обслуживание приостановлено. Сначала возобновите его."],
    ["site_not_found", "Сайт не найден у этого клиента. Обновите карточку."],
    ["publishing_paused", "Публикации стоят на паузе. Сначала снимите паузу."],
    ["package_ended", "Срок тарифа закончился. Назначьте действующий пакет."],
    ["site_changed", "Адрес сайта изменился. Обновите карточку и проверьте адрес."],
    ["package_changed", "Тариф уже изменен другим сотрудником. Обновите карточку."],
    ["assignment_changed", "Тариф уже изменен другим сотрудником. Обновите карточку."],
    ["autopublish_enabled", "Сначала выключите автопубликацию."],
    ["package_unchanged", "Этот тариф уже назначен с указанной датой."],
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

  it("без оплаты не включает публикацию", async () => {
    panel({ getServiceActivation: vi.fn().mockResolvedValue({ ...activation, eligible: false, reason: "payment_required" }) });
    await userEvent.selectOptions(await screen.findByLabelText("Сайт клиента"), "s1");
    expect(screen.getByText("Для публикации нужна подтвержденная оплата за текущий период.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Включить автопубликацию" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("позволяет выключить разрешение при ожидании оплаты", async () => {
    const api = panel({ getServiceActivation: vi.fn().mockResolvedValue({ ...activation, site_id: "s2", enabled: true, eligible: false, reason: "payment_required" }) });
    expect(await screen.findByText("Разрешение включено, публикация ожидает")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Выключить автопубликацию" }));
    expect(api.setServiceActivation).toHaveBeenCalledWith("c1", { site_id: "s2", site_url: "https://two.example", package_id: "k1", enabled: false });
  });

  it("заменяет пакет после подтверждения и передает дату", async () => {
    const api = panel();
    await userEvent.selectOptions(await screen.findByLabelText("Тариф"), "p1");
    const date = screen.getByLabelText("Дата начала");
    await userEvent.clear(date);
    await userEvent.type(date, "2026-12-20");
    await userEvent.click(screen.getByRole("button", { name: "Назначить тариф вручную" }));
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
    expect(screen.getByText(/Изменения доступны 10 минут после входа/)).toBeTruthy();
    expect(screen.queryByLabelText("Код из приложения")).toBeNull();
  });

  it("назначает тариф и включает публикацию одним запросом для выбранного сайта", async () => {
    const api = panel();
    await userEvent.selectOptions(await screen.findByLabelText("Тариф"), "p1");
    const action = screen.getByRole("button", { name: "Назначить тариф и включить автопубликацию" });
    expect((action as HTMLButtonElement).disabled).toBe(true);
    await userEvent.selectOptions(screen.getByLabelText("Сайт для автопубликации"), "s2");
    await userEvent.click(action);
    expect(api.setServicePackage).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить замену и автопубликацию" }));
    expect(api.setServicePackage).toHaveBeenCalledWith("c1", expect.objectContaining({
      expected_package_id: "k1", plan_id: "p1", carry_over: true,
      auto_publish: { site_id: "s2", site_url: "https://two.example" },
    }));
    expect(api.setServiceActivation).not.toHaveBeenCalled();
  });

  it("сбрасывает подтверждение при смене режима, сайта и тарифа", async () => {
    const api = panel();
    await userEvent.selectOptions(await screen.findByLabelText("Тариф"), "p1");
    await userEvent.selectOptions(screen.getByLabelText("Сайт для автопубликации"), "s1");
    await userEvent.click(screen.getByRole("button", { name: "Назначить тариф и включить автопубликацию" }));
    await userEvent.click(screen.getByRole("button", { name: "Назначить тариф вручную" }));
    expect(api.setServicePackage).not.toHaveBeenCalled();
    await userEvent.selectOptions(screen.getByLabelText("Сайт для автопубликации"), "s2");
    expect(screen.queryByRole("button", { name: "Да, заменить тариф" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Назначить тариф вручную" }));
    await userEvent.selectOptions(screen.getByLabelText("Тариф"), "");
    expect(screen.queryByRole("button", { name: "Да, заменить тариф" })).toBeNull();
    expect(api.setServicePackage).not.toHaveBeenCalled();
  });
});
