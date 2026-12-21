import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import type { Api, Me, Project } from "../../api/types";
import { currentPromotion, PromotionHome, promotionHold } from "./PromotionHome";

const project: Project = { id: "p", name: "Сайт", slug: "p", current: true, role: "owner", site_url: null, promotion: "scheduled" };
function show(state: NonNullable<ReturnType<typeof promotionHold>>, getPackage = vi.fn()) {
  render(<MemoryRouter><ApiProvider api={{ getPackage } as unknown as Api}><PromotionHome state={state} name="example.test" /></ApiProvider></MemoryRouter>);
  return getPackage;
}

describe("Главная до запуска и во время паузы", () => {
  it("использует только состояние текущего проекта при совпадении роли, исключает поддержку", () => {
    const me = { client: { id: "p" }, membership_role: "owner", projects: [project] } as Me;
    expect(promotionHold(me)).toBe("scheduled");
    expect(promotionHold({ ...me, projects: [{ ...project, promotion: "paused" }] })).toBe("paused");
    expect(promotionHold({ ...me, projects: [{ ...project, id: "another" }] })).toBeNull();
    expect(promotionHold({ ...me, projects: [{ ...project, role: "member" }] })).toBeNull();
    expect(promotionHold({ ...me, projects: [{ ...project, promotion: "enabled" }] })).toBeNull();
    expect(promotionHold({ ...me, projects: undefined })).toBeNull();
    expect(promotionHold({ ...me, membership_role: "member" })).toBeNull();
    expect(promotionHold({ ...me, support: {} } as Me)).toBeNull();
  });

  it.each([
    ["setup", "Продвижение не подключено"],
    ["awaiting_payment", "Ждем подтверждения оплаты"],
    ["completed", "Продвижение завершено"],
  ] as const)("для владельца при %s оставляет историю без обещаний публикации", (promotion, title) => {
    const me = { client: { id: "p" }, membership_role: "owner", projects: [{ ...project, promotion }] } as Me;
    expect(promotionHold(me)).toBe(promotion);
    expect(promotionHold({ ...me, projects: [{ ...project, promotion: "finishing" }] })).toBeNull();
    const getPackage = show(promotion);
    expect(screen.getByRole("heading", { name: title })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Аналитика" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Вышедшие материалы" })).toBeTruthy();
    expect(getPackage).not.toHaveBeenCalled();
    expect(document.body.textContent).not.toMatch(/выйдет|утвердить|запланировано/i);
  });

  it("участнику показывает только факт паузы выбранного проекта без запроса тарифа", () => {
    const shared: Project = { ...project, role: "member", promotion: "paused" };
    const me = { client: { id: "p" }, membership_role: "member", projects: [shared] } as Me;
    expect(promotionHold(me)).toBe("paused");
    expect(currentPromotion({ ...me, projects: [{ ...shared, current: false }] })).toBeUndefined();
    expect(currentPromotion({ ...me, projects: [{ ...shared, promotion: "scheduled" }] })).toBeUndefined();
    expect(currentPromotion({ ...me, projects: [{ ...shared, promotion: "awaiting_payment" }] })).toBeUndefined();
    expect(currentPromotion({ ...me, support: {} } as Me)).toBeUndefined();
    const getPackage = show("paused");
    expect(screen.getByText("Продвижение приостановлено")).toBeTruthy();
    expect(getPackage).not.toHaveBeenCalled();
  });

  it("до старта показывает дату действующего договора и настройки без цены и запуска работ", async () => {
    show("scheduled", vi.fn().mockResolvedValue({ package: { closed: false, started_on: "2027-01-03", price_minor: 4500000 } }));
    expect((await screen.findByText("03.01.2027")).getAttribute("datetime")).toBe("2027-01-03");
    expect(screen.getByRole("link", { name: "Проверить подключения" }).getAttribute("href")).toBe("/connect");
    expect(document.body.textContent).not.toMatch(/45000|₽|Купить|Утвердить/);
  });

  it("после сбоя позволяет заново проверить дату, игнорирует закрытый договор", async () => {
    const getPackage = vi.fn().mockRejectedValueOnce(new Error("network"))
      .mockResolvedValueOnce({ package: { closed: true, started_on: "2025-01-01" } })
      .mockResolvedValue({ package: { closed: false, started_on: "2027-02-28" } });
    show("scheduled", getPackage);
    const retry = () => screen.findByRole("button", { name: "Проверить дату еще раз" });
    await userEvent.click(await retry());
    await retry();
    expect(screen.queryByText("01.01.2025")).toBeNull();
    await userEvent.click(await retry());
    expect(await screen.findByText("28.02.2027")).toBeTruthy();
  });

  it("при паузе дает доступ к истории и связи с менеджером без запроса тарифа", () => {
    const getPackage = show("paused");
    expect(screen.getByText("Продвижение приостановлено")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Связаться с менеджером" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Аналитика" }).getAttribute("href")).toBe("/analytics");
    expect(screen.getByRole("link", { name: "Вышедшие материалы" }).getAttribute("href")).toBe("/published");
    expect(screen.queryByRole("link", { name: "Проверить подключения" })).toBeNull();
    expect(getPackage).not.toHaveBeenCalled();
  });
});
