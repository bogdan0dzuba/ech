import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeAuditPage } from "../api/client";
import { ApiRequestError, type Api, type AuditEntry } from "../api/types";
import Audit, { actionText, detailText } from "./Audit";

const entry = (id: string, over: Partial<AuditEntry> = {}): AuditEntry => ({
  id,
  at: "2026-12-10T12:00:00Z",
  actor_role: "super_admin",
  actor_name: "Иван",
  action: "signup.mode",
  object_id: "x",
  detail: { before: "closed", after: "open" },
  ...over,
});

function open(listAudit: ReturnType<typeof vi.fn>) {
  render(
    <ApiProvider api={{ listAudit } as unknown as Api}>
      <MemoryRouter>
        <Audit />
      </MemoryRouter>
    </ApiProvider>,
  );
}

describe("Журнал действий", () => {
  it("пустой журнал: «Нет данных», не ноль", async () => {
    open(vi.fn().mockResolvedValue({ items: [], next_before: null }));
    expect(await screen.findByText("Нет данных")).toBeTruthy();
  });

  it("показывает записи, подгружает старые и фильтрует", async () => {
    const list = vi
      .fn()
      .mockResolvedValueOnce({ items: [entry("2")], next_before: "2" })
      .mockResolvedValueOnce({ items: [entry("1", { action: "ai_key.create", actor_name: null, actor_role: "system", detail: {} })], next_before: null })
      .mockResolvedValue({ items: [], next_before: null });
    open(list);
    expect(await screen.findByText("Изменен режим регистрации")).toBeTruthy();
    fireEvent.click(screen.getByText("Показать более старые"));
    expect(await screen.findByText("Добавлен ключ ИИ")).toBeTruthy();
    expect(list).toHaveBeenLastCalledWith({ action: undefined, before: "2" });
    expect(screen.queryByText("Показать более старые")).toBeNull();
    fireEvent.change(screen.getByLabelText("Показать"), { target: { value: "signup" } });
    await waitFor(() => expect(list).toHaveBeenLastCalledWith({ action: "signup", before: undefined }));
  });

  it("закрытый раздел: уведомление, не ошибка загрузки", async () => {
    open(vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)));
    expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
  });

  it("сбой: сообщение и повтор", async () => {
    open(vi.fn().mockRejectedValue(new ApiRequestError("network", 0)));
    expect(await screen.findByText("Не удалось загрузить журнал")).toBeTruthy();
  });
});

describe("разбор ответа журнала", () => {
  it("оставляет только простые значения", () => {
    const p = normalizeAuditPage({ items: [{ id: 5, at: "t", actor_role: "admin", action: "a", object_id: "o", detail: { k: { x: 1 }, l: [1, { y: 2 }], s: "v" } }], next_before: null });
    expect(p.items[0].detail).toEqual({ k: null, l: [1, null], s: "v" });
    expect(() => normalizeAuditPage({})).toThrow();
  });
  it("действие словами: известное, шаг раздела и незнакомое", () => {
    expect(actionText("admin.enable")).toBe("Админу включен вход");
    expect(actionText("page_edit.approved")).toBe("Правка страницы: approved");
    expect(actionText("новое.действие")).toBe("новое.действие");
    expect(detailText({ before: "suspended", after: null }, "client.status")).toBe("было: приостановлен; стало: статус не задан");
  });
  it("detailText", () => {
    expect(detailText({})).toBe("нет данных");
    expect(detailText({ a: true, l: [], n: null })).toBe("a: да; l: пусто; n: нет данных");
    expect(detailText({ before: "in_work", after: "done" }, "audit_lead.status")).toBe("было: в работе; стало: обработана");
    expect(detailText({ added: ["finance"], removed: ["api"] }, "admin.sections")).toBe("открыто: ДДС и финансы; закрыто: API и интеграции");
    expect(detailText({ added: ["новый_раздел"] }, "admin.sections")).toBe("открыто: новый_раздел");
  });
});
