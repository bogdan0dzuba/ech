import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { developerSpec, handoffHash, type ConnectContext } from "../connectPrompts";
import Handoff, { isHandoffPath } from "./Handoff";

// Задание разработчику по ссылке (поручение владельца 18.12.2026): страница открывается без входа и ничего не грузит с сервера.
// Кнопки, которые его копируют, проверяет BlogStep.test.tsx.

const LIDA: ConnectContext = { siteUrl: "https://lida-ai.ru", blogUrl: "https://lida-ai.ru/blog/", engine: "static", generator: null, method: "github_app", cabinetUrl: "http://localhost:3000/connect" };

afterEach(() => {
  window.location.hash = "";
  vi.restoreAllMocks();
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
