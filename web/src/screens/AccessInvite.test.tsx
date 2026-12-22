import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AccessInvite, { invitationMessage, siteDomain, stateText } from "./AccessInvite";
import { setActiveProject } from "../api/project";
import { ApiRequestError } from "../api/types";

const mocks = vi.hoisted(() => ({
  me: { client: { id: "p1" }, site: { url: "https://www.example.com/path" }, membership_role: "owner", support: null as null | object },
  refresh: vi.fn().mockResolvedValue(undefined),
  api: {
    getAccessLink: vi.fn(),
    issueAccessLink: vi.fn(),
    revokeAccessLink: vi.fn(),
  },
}));
vi.mock("../auth/session", () => ({ useMe: () => mocks.me, useSession: () => ({ refresh: mocks.refresh }) }));
vi.mock("../api/context", () => ({ useApi: () => mocks.api }));

const reasons = { yandex: null, google: null };
const empty = { active: false, domain: "www.example.com", yandex: "missing" as const, google: "missing" as const, reasons, expires_at: null };
const issued = { ...empty, active: true, yandex: "pending" as const, google: "waiting" as const, expires_at: "2030-01-01T00:00:00Z", url: "https://api.echo-ai.tech/access-link#token" };
const draw = (at = "/connect") => render(<MemoryRouter initialEntries={[at]}><AccessInvite /></MemoryRouter>);

beforeEach(() => {
  vi.clearAllMocks();
  mocks.me.client.id = "p1";
  mocks.me.membership_role = "owner";
  mocks.me.support = null;
  setActiveProject("p1");
  mocks.api.getAccessLink.mockResolvedValue(empty);
  mocks.api.issueAccessLink.mockResolvedValue(issued);
  mocks.api.revokeAccessLink.mockResolvedValue(empty);
});
afterEach(() => { cleanup(); setActiveProject(null); vi.useRealTimers(); });

describe("«Запросить доступы» (Issue #1206)", () => {
  it("домен берется как есть, опасные адреса не принимаются", () => {
    expect(siteDomain("https://www.example.com/path")).toBe("www.example.com");
    expect(siteDomain("javascript:alert(1)")).toBeNull();
    expect(siteDomain("https://user@example.com")).toBeNull();
    expect(invitationMessage("example.com", issued.url)).toContain(issued.url);
  });

  it("одна кнопка выдает ссылку, сообщение и QR; отзыв с подтверждением", async () => {
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    await screen.findByDisplayValue(issued.url);
    expect(mocks.api.issueAccessLink).toHaveBeenCalledWith("www.example.com", false);
    fireEvent.click(screen.getByText("Показать QR-код"));
    expect(screen.getByRole("img", { name: "QR-код приглашения" }).tagName.toLowerCase()).toBe("svg");
    fireEvent.click(screen.getByText("Текст сообщения"));
    expect(screen.getByLabelText("Сообщение клиенту")).toHaveProperty("value", expect.stringContaining(issued.url));
    fireEvent.click(screen.getByText("Отозвать ссылку"));
    expect(mocks.api.revokeAccessLink).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Да, отозвать"));
    await waitFor(() => expect(mocks.api.revokeAccessLink).toHaveBeenCalledWith("www.example.com"));
    await screen.findByRole("button", { name: "Запросить доступы" });
    expect(screen.queryByDisplayValue(issued.url)).toBeNull();
  });

  it("строка Telegram: состояние словами, без бота строки нет", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, telegram: "waiting" });
    draw();
    await screen.findByText("Telegram-канал: ждем код в канале или подтверждение");
    const changed = vi.fn();
    window.addEventListener("echo-telegram-changed", changed);
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, telegram: "connected", telegram_channel: "Кухни" });
    fireEvent(document, new Event("visibilitychange"));
    await screen.findByText("Telegram-канал: подключен, «Кухни». Проверьте, что это канал клиента");
    expect(changed).toHaveBeenCalledTimes(1);
    window.removeEventListener("echo-telegram-changed", changed);
    cleanup();
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, telegram: null });
    draw();
    await screen.findByText(/^Google:/);
    expect(screen.queryByText(/Telegram-канал:/)).toBeNull();
  });

  it("после перезагрузки ссылки нет: новая только с подтверждением, прежняя перестанет действовать", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined });
    draw();
    await screen.findByText(/Ссылку показываем один раз/);
    fireEvent.click(screen.getByText("Создать новую ссылку"));
    expect(mocks.api.issueAccessLink).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Да, создать"));
    await screen.findByDisplayValue(issued.url);
  });

  it("причина отказа и потеря доступа словами", () => {
    const failed = { ...issued, yandex: "failed" as const, reasons: { yandex: "other_account" as const, google: null } };
    expect(stateText(failed, "yandex")).toContain("Чтобы сменить аккаунт");
    expect(stateText({ ...issued, yandex: "missing" }, "yandex")).toBe("не подключено: в аккаунте клиента этого сайта нет");
    expect(stateText({ ...issued, yandex: "connected", reasons: { yandex: "unproven", google: null } }, "yandex")).toContain("убедитесь, что это аккаунт клиента");
    expect(stateText({ ...issued, google: "missing", reasons: { yandex: null, google: "saved" } }, "google")).toContain("отключите Google в «Настройках»");
    expect(stateText({ ...failed, yandex: "lost" }, "yandex")).toContain("отправьте новую ссылку");
    expect(stateText({ ...issued, yandex: "unknown" as never }, "yandex")).toBe("нет данных");
  });

  it("прежнего аккаунта больше нет: выбор снимается только после подтверждения", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, yandex: "missing", reasons: { yandex: "saved", google: null } });
    draw();
    await screen.findByText(/прав на сайт не видно/);
    fireEvent.click(screen.getByText("Прежнего аккаунта больше нет"));
    expect(screen.getByText(/Снимем прежний счетчик/)).toBeTruthy();
    expect(mocks.api.issueAccessLink).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Да, создать"));
    await screen.findByDisplayValue(issued.url);
    expect(mocks.api.issueAccessLink).toHaveBeenCalledWith("www.example.com", true);
  });

  it("клиент подключил сервис: остальные строки экрана перечитываются", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    draw();
    await screen.findByText("Яндекс: не подключено");
    expect(mocks.refresh).not.toHaveBeenCalled();
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined, yandex: "connected" });
    await vi.advanceTimersByTimeAsync(15000);
    await screen.findByText("Яндекс: подключено");
    expect(mocks.refresh).toHaveBeenCalledTimes(1);
  });

  it("код сервера показывается словами", async () => {
    mocks.api.issueAccessLink.mockRejectedValue(new ApiRequestError("too_many_requests", 429, { retry_after: 60 }));
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    expect((await screen.findByRole("alert")).textContent).toContain("слишком много запросов");
  });

  it("переход «Запросить доступ» с других экранов ставит фокус на карточку", async () => {
    draw("/connect#access-invite");
    await screen.findByRole("button", { name: "Запросить доступы" });
    expect(document.activeElement?.id).toBe("access-invite");
  });

  it("участнику и поддержке карточка не показывается", () => {
    mocks.me.membership_role = "member";
    const view = draw();
    expect(view.container.textContent).toBe("");
    view.unmount();
    mocks.me.membership_role = "owner";
    mocks.me.support = {};
    expect(draw().container.textContent).toBe("");
    expect(mocks.api.getAccessLink).not.toHaveBeenCalled();
  });

  it("ответ после смены проекта отбрасывается", async () => {
    let finish: (value: typeof issued) => void = () => {};
    mocks.api.issueAccessLink.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    draw();
    fireEvent.click(await screen.findByRole("button", { name: "Запросить доступы" }));
    setActiveProject("p2");
    finish(issued);
    await waitFor(() => expect(mocks.api.issueAccessLink).toHaveBeenCalled());
    expect(screen.queryByDisplayValue(issued.url)).toBeNull();
  });
});
