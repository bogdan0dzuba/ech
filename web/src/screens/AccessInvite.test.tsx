import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import AccessInvite, { invitationMessage, siteDomain } from "./AccessInvite";
import { setActiveProject } from "../api/project";

const mocks = vi.hoisted(() => ({
  me: { client: { id: "p1" }, site: { url: "https://www.example.com/path" }, membership_role: "owner", support: null as null | object },
  api: {
    getAccessLink: vi.fn(),
    issueAccessLink: vi.fn(),
    revokeAccessLink: vi.fn(),
  },
}));
vi.mock("../auth/session", () => ({ useMe: () => mocks.me }));
vi.mock("../api/context", () => ({ useApi: () => mocks.api }));

const empty = { active: false, domain: "www.example.com", yandex: "missing", google: "missing", expires_at: null };
const issued = { ...empty, active: true, yandex: "pending", google: "waiting", expires_at: "2030-01-01T00:00:00Z", url: "https://app.echo-ai.tech/access/token" };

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
afterEach(() => { cleanup(); setActiveProject(null); });

describe("access invitation", () => {
  it("preserves www and rejects unsafe site addresses", () => {
    expect(siteDomain("https://www.example.com/path")).toBe("www.example.com");
    expect(siteDomain("javascript:alert(1)")).toBeNull();
    expect(siteDomain("https://user@example.com")).toBeNull();
    expect(invitationMessage("example.com", issued.url)).toContain(issued.url);
  });
  it("issues, displays a local QR and revokes after confirmation", async () => {
    render(<AccessInvite />);
    fireEvent.click(await screen.findByText("Запросить доступы"));
    fireEvent.change(screen.getByLabelText("Почта клиента"), { target: { value: "client@example.com" } });
    fireEvent.click(screen.getByText("Создать приглашение"));
    await screen.findByDisplayValue(issued.url);
    expect(mocks.api.issueAccessLink).toHaveBeenCalledWith({ email: "client@example.com", domain: "www.example.com" });
    fireEvent.click(screen.getByText("Показать QR-код"));
    expect(screen.getByRole("img", { name: "QR-код приглашения" }).tagName.toLowerCase()).toBe("svg");
    fireEvent.click(screen.getByText("Текст сообщения"));
    expect(screen.getByLabelText("Сообщение клиенту")).toHaveProperty("value", expect.stringContaining(issued.url));
    fireEvent.click(screen.getByText("Отозвать"));
    expect(mocks.api.revokeAccessLink).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Подтвердить отзыв"));
    await waitFor(() => expect(mocks.api.revokeAccessLink).toHaveBeenCalledWith("www.example.com"));
    await screen.findByText("Запросить доступы");
    expect(screen.queryByDisplayValue(issued.url)).toBeNull();
  });
  it("sends a separate Google email only when selected", async () => {
    render(<AccessInvite />);
    fireEvent.click(await screen.findByText("Запросить доступы"));
    expect(screen.queryByLabelText("Почта Google")).toBeNull();
    fireEvent.change(screen.getByLabelText("Почта клиента"), { target: { value: "client@example.com" } });
    fireEvent.click(screen.getByLabelText("У Google другая почта"));
    fireEvent.change(screen.getByLabelText("Почта Google"), { target: { value: "google@example.com" } });
    fireEvent.click(screen.getByText("Создать приглашение"));
    await screen.findByDisplayValue(issued.url);
    expect(mocks.api.issueAccessLink).toHaveBeenCalledWith({ email: "client@example.com", domain: "www.example.com", google_email: "google@example.com" });
  });
  it("requires reissue after reload when only status is available", async () => {
    mocks.api.getAccessLink.mockResolvedValue({ ...issued, url: undefined });
    render(<AccessInvite />);
    await screen.findByText(/Для получения новой ссылки/);
    fireEvent.click(screen.getByText("Перевыпустить"));
    fireEvent.click(screen.getByText("Продолжить"));
    expect(screen.getByLabelText("Почта клиента")).toBeTruthy();
  });
  it("hides controls for members and support", () => {
    mocks.me.membership_role = "member";
    const view = render(<AccessInvite />);
    expect(view.container.textContent).toBe("");
    mocks.me.membership_role = "owner";
    mocks.me.support = {};
    view.rerender(<AccessInvite />);
    expect(view.container.textContent).toBe("");
    expect(mocks.api.getAccessLink).not.toHaveBeenCalled();
  });
  it("discards an issue response after switching projects", async () => {
    let finish: (value: typeof issued) => void = () => {};
    mocks.api.issueAccessLink.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    render(<AccessInvite />);
    fireEvent.click(await screen.findByText("Запросить доступы"));
    fireEvent.change(screen.getByLabelText("Почта клиента"), { target: { value: "client@example.com" } });
    fireEvent.click(screen.getByText("Создать приглашение"));
    setActiveProject("p2");
    finish(issued);
    await waitFor(() => expect(mocks.api.issueAccessLink).toHaveBeenCalled());
    expect(screen.queryByDisplayValue(issued.url)).toBeNull();
  });
});
