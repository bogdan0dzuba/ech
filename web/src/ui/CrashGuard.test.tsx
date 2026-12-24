import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { CrashGuard } from "./CrashGuard";

beforeEach(() => void vi.spyOn(console, "error").mockImplementation(() => undefined));
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function Broken(): never {
  throw new TypeError("нет поля days");
}

it("ошибка экрана: вместо белой страницы причина и кнопки, соседнее меню остается", () => {
  render(<><nav>Меню</nav><CrashGuard resetKey="a|/connect"><Broken /></CrashGuard></>);
  expect(screen.getByText("Меню")).toBeTruthy();
  const box = screen.getByRole("alert");
  expect(box.textContent).toContain("Экран не открылся");
  expect(box.textContent).toContain("TypeError: нет поля days");
  expect(screen.getByRole("button", { name: "Обновить страницу" })).toBeTruthy();
  expect(screen.getByRole("link", { name: "На главную" }).getAttribute("href")).toBe("/");
});

it("другой адрес рисуется заново, тот же адрес ошибку не прячет", () => {
  const view = render(<CrashGuard resetKey="a|/connect"><Broken /></CrashGuard>);
  view.rerender(<CrashGuard resetKey="a|/connect"><p>Статьи</p></CrashGuard>);
  expect(screen.getByRole("alert")).toBeTruthy();
  view.rerender(<CrashGuard resetKey="a|/articles"><p>Статьи</p></CrashGuard>);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText("Статьи")).toBeTruthy();
});

it.each([
  "Failed to fetch dynamically imported module: https://app.test/assets/Connect-a1.js",
  "error loading dynamically imported module: https://app.test/assets/Connect-a1.js",
  "Importing a module script failed.",
  "'text/html' is not a valid JavaScript MIME type.",
])("файл экрана не пришел: говорим об интернете, а не об ошибке кабинета (%s)", (text) => {
  function NoFile(): never {
    throw new TypeError(text);
  }
  render(<CrashGuard resetKey="a|/connect"><NoFile /></CrashGuard>);
  const box = screen.getByRole("alert");
  expect(box.textContent).toContain("Экран не загрузился");
  expect(box.textContent).toContain("Проверьте интернет");
  expect(box.textContent).not.toContain("случилась ошибка");
});
