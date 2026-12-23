import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { agentConnectPrompt, developerSpec, handoffHash, type ConnectContext } from "../connectPrompts";
import Handoff, { isHandoffPath } from "./Handoff";
import { HandoffActions } from "./HandoffActions";

// Передача подключения помощнику (поручение владельца 18.12.2026): кнопки кабинета копируют одноразовое задание на
// подключение и ТЗ, ссылка открывает страницу без входа, которая ничего не грузит с сервера.

const LIDA: ConnectContext = { siteUrl: "https://lida-ai.ru", blogUrl: "https://lida-ai.ru/blog/", engine: "static", generator: null, method: "github_app", cabinetUrl: "http://localhost:3000/connect" };

function clipboard() {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  return writeText;
}

afterEach(() => {
  window.location.hash = "";
  vi.restoreAllMocks();
});

describe("кнопки передачи подключения", () => {
  it("«Передать задачу ИИ-агенту» копирует задание на подключение, «Инструкция для разработчика» копирует ТЗ", async () => {
    const user = userEvent.setup(); // до подмены буфера: setup ставит свой
    const writeText = clipboard();
    render(<HandoffActions ctx={LIDA} />);
    await user.click(screen.getByRole("button", { name: "Передать задачу ИИ-агенту" }));
    expect(writeText).toHaveBeenLastCalledWith(agentConnectPrompt(LIDA));
    await user.click(screen.getByRole("button", { name: "Инструкция для разработчика" }));
    expect(writeText).toHaveBeenLastCalledWith(developerSpec(LIDA));
  });

  it("«Отправить ссылку разработчику» без меню «Поделиться» копирует ссылку /handoff с адресом сайта и без имени клиента", async () => {
    const user = userEvent.setup();
    const writeText = clipboard();
    Object.defineProperty(navigator, "share", { value: undefined, configurable: true });
    render(<HandoffActions ctx={LIDA} />);
    await user.click(screen.getByRole("button", { name: "Отправить ссылку разработчику" }));
    const link = writeText.mock.calls.at(-1)![0] as string;
    expect(link).toBe(`${window.location.origin}/handoff#${handoffHash(LIDA, "dev")}`);
    expect(link).not.toMatch(/token|brief|client/i);
  });

  // раунд 13 (Issue 1206), п. 16: кабинет принимает и такие разделы, а получатель ссылки нет
  it.each(["/%D0%B1%D0%BB%D0%BE%D0%B3/", "/Blog/", "/ru/a/b/c/blog/", `/${"a".repeat(83)}/`])("раздел %s: ссылки, которая не откроется, нет, а текст копируется с верным разделом", async (path) => {
    const user = userEvent.setup();
    const writeText = clipboard();
    const ctx = { ...LIDA, blogUrl: `https://lida-ai.ru${path}` };
    const { container } = render(<HandoffActions ctx={ctx} />);
    expect(screen.queryByRole("button", { name: "Отправить ссылку разработчику" })).toBeNull();
    expect(container.querySelector('a[href*="/handoff"]')).toBeNull();
    expect(screen.getByText(/Ссылкой эту инструкцию не отправить/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Инструкция для разработчика" }));
    expect(writeText.mock.calls.at(-1)![0]).toContain(ctx.blogUrl);
  });

  it("обычный раздел: ссылка есть, о ее отсутствии не говорим", () => {
    render(<HandoffActions ctx={LIDA} />);
    expect(screen.getByRole("button", { name: "Отправить ссылку разработчику" })).toBeTruthy();
    expect(screen.queryByText(/Ссылкой эту инструкцию не отправить/)).toBeNull();
  });

  it("буфер недоступен: текст раскрывается, чтобы выделить вручную", async () => {
    const user = userEvent.setup();
    Object.defineProperty(navigator, "clipboard", { value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) }, configurable: true });
    const { container } = render(<HandoffActions ctx={LIDA} />);
    await user.click(screen.getByRole("button", { name: "Передать задачу ИИ-агенту" }));
    await waitFor(() => expect(container.querySelector('[data-handoff-text="agent"]')!.closest("details")!.open).toBe(true));
  });
});

describe("страница задания по ссылке", () => {
  it("собирает ТЗ из ссылки на месте и сама у сервера ничего не запрашивает (main.tsx рисует ее без API и сессии)", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    window.location.hash = handoffHash(LIDA, "dev");
    const { container } = render(<Handoff />);
    expect(screen.getByRole("heading", { name: "Инструкция для разработчика" })).toBeTruthy();
    expect(container.querySelector("[data-handoff-page]")!.textContent).toBe(developerSpec({ ...LIDA, cabinetUrl: `${window.location.origin}/connect` }));
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("путь /handoff узнается main.tsx до оболочки кабинета, другие пути нет", () => {
    expect(isHandoffPath("/handoff")).toBe(true);
    expect(isHandoffPath("/handoff/")).toBe(true);
    expect(isHandoffPath("/")).toBe(false);
    expect(isHandoffPath("/handoffx")).toBe(false);
    expect(isHandoffPath("/connect")).toBe(false);
  });

  it("задание для ИИ-агента по ссылке for=agent", () => {
    window.location.hash = handoffHash(LIDA, "agent");
    render(<Handoff />);
    expect(screen.getByRole("heading", { name: "Задание для ИИ-агента" })).toBeTruthy();
  });

  it("испорченная ссылка: только «Ссылка неполная», значения из нее не показываются", () => {
    window.location.hash = "v=1&for=dev&site=" + encodeURIComponent("javascript:alert(1)");
    const { container } = render(<Handoff />);
    expect(screen.getByRole("heading", { name: "Ссылка неполная" })).toBeTruthy();
    expect(container.textContent).not.toContain("javascript");
  });
});
