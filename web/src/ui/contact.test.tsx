import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { CONTACT_URL } from "../config";
import { Banner, EmptyState, ErrorState } from "./kit";

const link = (name: RegExp) => screen.getByRole("link", { name }) as HTMLAnchorElement;

describe("«Напишите нам» ведет на контакты (Issue 565)", () => {
  it.each([
    ["плашка", <Banner kind="crit">Сайт ответил неожиданно. Попробуйте позже или напишите нам.</Banner>],
    ["пустое состояние", <EmptyState title="Нет">Возможно, ссылка устарела. Напишите нам, подскажем.</EmptyState>],
    ["ошибка", <ErrorState title="Сбой" hint="Напишите в поддержку, объединим вручную." />],
  ])("%s", (_, node) => {
    const { container } = render(node);
    const a = link(/напишите/i);
    expect(a.href).toBe(CONTACT_URL);
    expect(a.target).toBe("_blank");
    expect(a.rel).toContain("noopener");
    expect(container.textContent).toMatch(/[Нн]апишите (нам|в поддержку)[,.]/);
  });

  it("строка среди элементов и чужое «напишите» без адресата", () => {
    render(
      <Banner>
        <b>Важно.</b> Если не уверены, напишите нам. Напишите комментарий.
      </Banner>,
    );
    expect(screen.getAllByRole("link")).toHaveLength(1);
    expect(screen.getByText("Важно.")).toBeTruthy();
  });
});
