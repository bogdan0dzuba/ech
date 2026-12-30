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
    expect(actionText("page_edit.approved")).toBe("Правка страницы: одобрена");
    expect(actionText("новое.действие")).toBe("новое.действие");
    expect(detailText({ before: "suspended", after: null }, "client.status")).toBe("было: приостановлен; стало: статус не задан");
  });
  it("действия и значения, которые пишет сервер, названы словами (Issue #905)", () => {
    const actions = [
      "bank_feed.topic", "team_alert.topic", "admin.invite_mail_result", "client.invite_mail", "client.invite_mail_result", "client.slug_released",
      "content_input.phrases", "content_input.queries", "content_input.plan_seen", "content_input.plan_missing", "service.activation",
      "draft_picture.switch", "draft_rewrite.switch", "threads_app.set", "threads_app.remove", "deletion.approved", "deletion.declined",
      "baseline.create", "baseline.control", "baseline.item", "baseline.capture", "baseline.seal", "deletion.alert.submitted", "deletion.alert_failed.overdue", "page_edit.proposed", "page_merge.resumed", "site_edit.rollback_start",
      "client.google_check", "client.google_check_asked", "client.google_check_failed",
    ];
    for (const action of actions) expect(actionText(action), action).not.toMatch(/[a-z]+[._][a-z]+/);
    expect(detailText({ mail_status: "accepted" }, "client.invite_mail")).toBe("письмо: принято почтой к отправке");
    expect(detailText({ chat_type: "supergroup", topic: true }, "bank_feed.linked")).toBe("вид чата: группа; в теме группы: да");
    expect(detailText({ fields: ["model", "base_url"] }, "ai_key.update")).toBe("поля: модель, адрес");
    expect(detailText({ method: "totp" }, "admin.totp_disable")).toBe("способ: приложение для кодов");
    expect(detailText({ reason: "revocation", how: "wiped", working_days: 2, overdue: false }, "audit_lead.erase")).toBe("причина: отзыв согласия; как: стерта только заявка; рабочих дней: 2; срок пропущен: нет");
    expect(detailText({ result: "found" }, "client.google_check")).toBe("итог: есть запись");
    expect(detailText({ field: "title", basis: "title_length" }, "site_edit.proposed")).toBe("что меняли: заголовок; основание: длина заголовка");
  });

  it("detailText", () => {
    expect(detailText({})).toBe("нет данных");
    expect(detailText({ a: true, l: [], n: null })).toBe("a: да; l: пусто; n: нет данных");
    expect(detailText({ before: "in_work", after: "done" }, "audit_lead.status")).toBe("было: в работе; стало: обработана");
    expect(detailText({ added: ["finance"], removed: ["api"] }, "admin.sections")).toBe("открыто: ДДС и финансы; закрыто: API и интеграции");
    expect(detailText({ added: ["новый_раздел"] }, "admin.sections")).toBe("открыто: новый_раздел");
  });
});
