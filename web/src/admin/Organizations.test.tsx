import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type OrganizationData } from "../api/types";
import Organizations from "./Organizations";

const group = { id: "g1", label: "Кедр", version: "12", sites: 1, covered_today: 1, mrr_minor: 125000, price_missing: 0 };
const project = { id: "p1", name: "Сайт", slug: "c-one", site_url: "https://shop.example", organization_id: "g1",
  link_id: "link-1", covered: true, active: true, mrr_minor: 125000 };
const data: OrganizationData = {
  today: "2026-12-11",
  organizations: [group, { ...group, id: "g2", label: "Ясень", sites: 0, covered_today: 0, mrr_minor: null }],
  projects: [project, { ...project, id: "p2", slug: "c-two", organization_id: null, link_id: null, mrr_minor: null }],
  history: [{ client_id: "p1", organization_id: "g1", started_at: "2026-12-10T12:00:00Z", ended_at: null }],
};

function mount(overrides: Partial<Api> = {}) {
  const api = {
    listOrganizations: vi.fn().mockResolvedValue(data),
    createOrganization: vi.fn().mockResolvedValue(data),
    renameOrganization: vi.fn().mockResolvedValue(data),
    setOrganization: vi.fn().mockResolvedValue(data),
    ...overrides,
  };
  render(<ApiProvider api={api as Api}><Organizations /></ApiProvider>);
  return api;
}

describe("Организации в финансах", () => {
  it("оставляет два сайта одного домена раздельными до подтверждения", async () => {
    const api = mount();
    await screen.findByText(/Платящих организаций — 1/);
    expect(screen.getByText(/сайтов без подтвержденной организации — 1/)).toBeTruthy();
    expect(screen.getByText("История связей")).toBeTruthy();
    expect(screen.getByText("Цена не задана")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Организация для c-two"), { target: { value: "g1" } });
    expect(api.setOrganization).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Подтвердить привязку" }));
    await waitFor(() => expect(api.setOrganization).toHaveBeenCalledWith("p2", {
      organization_id: "g1", expected_link_id: null, confirmed: true,
    }));
    await screen.findByText(/Состав изменен/);
  });

  it("сверяет сумму с группой без организации и фильтрует проекты по клику на группу", async () => {
    mount();
    const group = await screen.findByRole("link", { name: "Без подтвержденной организации" });
    expect(group.closest("tr")?.textContent).toContain("Без цены — 1");
    const total = screen.getByRole("link", { name: "Все сайты" }).closest("tr");
    expect(total?.textContent).toMatch(/1\s250,00/);
    expect(total?.textContent).toContain("Без цены — 1");
    fireEvent.click(group);
    expect(screen.queryByLabelText("Организация для c-one")).toBeNull();
    expect(screen.getByLabelText("Организация для c-two")).toBeTruthy();
  });

  it("перенос и отвязка передают версию показанной связи, отмена не делает запроса", async () => {
    const api = mount();
    const select = await screen.findByLabelText("Организация для c-one");
    fireEvent.change(select, { target: { value: "g2" } });
    fireEvent.click(screen.getByRole("button", { name: "Отмена" }));
    expect(api.setOrganization).not.toHaveBeenCalled();
    fireEvent.change(select, { target: { value: "g2" } });
    fireEvent.click(screen.getByRole("button", { name: "Подтвердить перенос" }));
    await screen.findByText(/Состав изменен/);
    expect(api.setOrganization).toHaveBeenCalledWith("p1", {
      organization_id: "g2", expected_link_id: "link-1", confirmed: true,
    });
    fireEvent.change(select, { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Подтвердить отвязку" }));
    await waitFor(() => expect(api.setOrganization).toHaveBeenLastCalledWith("p1", {
      organization_id: null, expected_link_id: "link-1", confirmed: true,
    }));
  });

  it("создание не привязывает проекты и не отправляет контакты", async () => {
    const api = mount();
    fireEvent.change(await screen.findByLabelText("Метка организации"), { target: { value: "  Осина  " } });
    fireEvent.click(screen.getByRole("button", { name: "Создать организацию" }));
    await screen.findByText(/Организация создана/);
    expect(api.createOrganization).toHaveBeenCalledWith("Осина");
    expect(api.setOrganization).not.toHaveBeenCalled();
    expect(screen.getByText(/Не указывайте ФИО/)).toBeTruthy();
  });

  it("переименовывает с показанной версией и не меняет связь проекта", async () => {
    const updated = { ...data, organizations: [{ ...group, label: "Осина", version: "13" }, data.organizations[1]] };
    const api = mount({ renameOrganization: vi.fn().mockResolvedValue(updated) });
    fireEvent.click(await screen.findByRole("button", { name: "Переименовать Кедр" }));
    fireEvent.change(screen.getByLabelText("Новая метка для Кедр"), { target: { value: "  Осина  " } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить метку" }));
    await screen.findByText(/Метка изменена/);
    expect(api.renameOrganization).toHaveBeenCalledWith("g1", { label: "Осина", expected_version: "12" });
    expect(api.setOrganization).not.toHaveBeenCalled();
    expect(screen.getByRole("link", { name: "Осина" })).toBeTruthy();
  });

  it("конфликт версии требует обновления и не повторяет запись", async () => {
    const rename = vi.fn().mockRejectedValue(new ApiRequestError("organization_label_changed", 409));
    mount({ renameOrganization: rename });
    fireEvent.click(await screen.findByRole("button", { name: "Переименовать Кедр" }));
    fireEvent.change(screen.getByLabelText("Новая метка для Кедр"), { target: { value: "Осина" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить метку" }));
    expect(await screen.findByText(/Метка изменилась/)).toBeTruthy();
    expect(rename).toHaveBeenCalledTimes(1);
    expect((screen.getByRole("button", { name: "Сохранить метку" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("отказ в праве при переименовании скрывает сведения", async () => {
    const view = mount({ renameOrganization: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) });
    fireEvent.click(await screen.findByRole("button", { name: "Переименовать Кедр" }));
    fireEvent.change(screen.getByLabelText("Новая метка для Кедр"), { target: { value: "Осина" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить метку" }));
    await screen.findByText("Раздел закрыт");
    expect(screen.queryByText("Кедр")).toBeNull();
    expect(view.setOrganization).not.toHaveBeenCalled();
  });

  it("при конфликте предлагает перечитать данные, без автоматического повтора", async () => {
    const set = vi.fn().mockRejectedValue(new ApiRequestError("organization_changed", 409));
    mount({ setOrganization: set });
    fireEvent.change(await screen.findByLabelText("Организация для c-one"), { target: { value: "g2" } });
    fireEvent.click(screen.getByRole("button", { name: "Подтвердить перенос" }));
    await screen.findByText(/Состав изменился/);
    expect(set).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/Состав изменен\./)).toBeNull();
  });

  it("после отзыва раздела скрывает названия и суммы", async () => {
    mount({ setOrganization: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) });
    fireEvent.change(await screen.findByLabelText("Организация для c-one"), { target: { value: "g2" } });
    fireEvent.click(screen.getByRole("button", { name: "Подтвердить перенос" }));
    await screen.findByText("Раздел закрыт");
    expect(screen.queryByText("Кедр")).toBeNull();
    expect(screen.queryByText(/1\s250,00/)).toBeNull();
  });
});
