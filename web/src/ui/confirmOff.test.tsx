import { StrictMode, type RefObject } from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ConfirmOff } from "./ConfirmOff";
import { useAlive } from "./useAlive";

afterEach(cleanup);

it("кнопки зовут каждая свое действие", () => {
  const yes = vi.fn();
  const no = vi.fn();
  render(<ConfirmOff busy={false} onYes={yes} onNo={no}>Отключить доступ?</ConfirmOff>);
  fireEvent.click(screen.getByRole("button", { name: "Не отключать" }));
  expect([yes.mock.calls.length, no.mock.calls.length]).toEqual([0, 1]);
  fireEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
  expect([yes.mock.calls.length, no.mock.calls.length]).toEqual([1, 1]);
});

it("чужое действие экрана закрывает обе кнопки, но не пишет «Отключаем…»", () => {
  const { rerender } = render(<ConfirmOff busy working={false} onYes={() => {}} onNo={() => {}}>Текст</ConfirmOff>);
  expect(screen.getByRole("button", { name: "Да, отключить" })).toHaveProperty("disabled", true);
  expect(screen.getByRole("button", { name: "Не отключать" })).toHaveProperty("disabled", true);
  rerender(<ConfirmOff busy onYes={() => {}} onNo={() => {}}>Текст</ConfirmOff>);
  expect(screen.getByRole("button", { name: "Отключаем…" })).toHaveProperty("disabled", true);
});

it("useAlive: на экране true, после ухода false, двойной запуск StrictMode не ломает", () => {
  let alive!: RefObject<boolean>;
  function Probe() {
    alive = useAlive();
    return null;
  }
  const { unmount } = render(<StrictMode><Probe /></StrictMode>);
  expect(alive.current).toBe(true);
  unmount();
  expect(alive.current).toBe(false);
});
