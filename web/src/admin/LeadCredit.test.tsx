import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type LeadAttribution } from "../api/types";
import LeadCredit from "./LeadCredit";

function mount(selected: string | null = null) {
  const candidate = { report_id: "r1", host: "one.example", lead_at: "2026-12-19T10:00:00Z", same_day: true, link_version: "v1" };
  const data: LeadAttribution = { enabled: true, total: 2, linked: 2, credited: selected ? 1 : 0, items: [{
    client_id: "c1", payment_id: "p1", name: "Первый сайт", paid_on: "2026-12-19", selected, version: "3",
    history: [], candidates: [candidate, { ...candidate, report_id: "r2", link_version: "v2" }],
  }] };
  const api = { listLeadAttribution: vi.fn().mockResolvedValue(data), assignLeadCredit: vi.fn().mockResolvedValue({ id: "4" }) };
  render(<ApiProvider api={api as unknown as Api}><LeadCredit /></ApiProvider>);
  return api;
}

it("повторно требует подтверждение для другой заявки и передает версии обеих связей", async () => {
  const api = mount();
  const select = await screen.findByRole("combobox");
  fireEvent.change(select, { target: { value: "r1" } });
  fireEvent.click(screen.getByLabelText(/Проверил время/));
  fireEvent.change(select, { target: { value: "r2" } });
  const button = screen.getByRole("button", { name: "Подтвердить источник" });
  expect(button.hasAttribute("disabled")).toBe(true);
  expect(api.assignLeadCredit).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(button);
  await waitFor(() => expect(api.listLeadAttribution).toHaveBeenCalledTimes(2));
  expect(api.assignLeadCredit).toHaveBeenCalledWith({ payment_id: "p1", report_id: "r2", expected_link: "v2", expected_version: "3", reason: "same_day" });
});

it("при изменениях в другой вкладке не повторяет снятие автоматически", async () => {
  const api = mount("r1");
  api.assignLeadCredit.mockRejectedValueOnce(new ApiRequestError("stale_credit", 409));
  fireEvent.click(await screen.findByRole("checkbox"));
  fireEvent.click(screen.getByRole("button", { name: "Снять связь" }));
  await screen.findByText(/Состав заявок или платежей изменился/);
  expect(api.assignLeadCredit).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("button", { name: "Снять связь" }).hasAttribute("disabled")).toBe(true);
});
