import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { Markdown } from "./Markdown";

const html = (src: string) => {
  const { container } = render(<MemoryRouter><Markdown source={src} /></MemoryRouter>);
  return container.innerHTML;
};

describe("показ Markdown", () => {
  it("не пропускает сырой HTML и скрипты", () => {
    const h = html('Текст <script>alert(1)</script> <img src=x onerror=alert(1)>');
    expect(h).not.toContain("<script");
    expect(h).not.toContain("<img");
  });
  it("ссылки: https и внутренние инструкции работают, javascript: нет", () => {
    const h = html("[a](https://a.ru) [b](/guides/never-share) [c](javascript:alert(1))");
    expect(h).toContain('href="https://a.ru"');
    expect(h).toContain('href="/guides/never-share"');
    expect(h).not.toContain("javascript:");
  });
  it("ссылка на инструкцию с номером счетчика работает, с чужим параметром нет", () => {
    const h = html("[a](/guides/foreign-account?counter=12345678) [b](/guides/foreign-account?x=1) [c](/guides/a?counter=abc)");
    expect(h).toContain('href="/guides/foreign-account?counter=12345678"');
    expect(h).not.toContain("x=1");
    expect(h).not.toContain("counter=abc");
  });
  it("таблица рисуется таблицей, сырой HTML в ячейке остается текстом (Issue #2008)", () => {
    const h = html("| Не передавайте | Почему |\n|---|---|\n| **Пароль** <img src=x> | не нужен |");
    expect(h).toContain("<th>Не передавайте</th>");
    expect(h).toContain("<strong>Пароль</strong>");
    expect(h).toContain('<td data-label="Почему">не нужен</td>');
    expect(h).not.toContain("<img");
    expect(h).not.toContain("|---");
  });
  it("списки и заголовки", () => {
    const h = html("## Шаги\n\n1. один\n2. два\n\n- пункт");
    expect(h).toContain("<h2>Шаги</h2>");
    expect(h).toContain("<ol>");
    expect(h).toContain("<ul>");
  });
});
