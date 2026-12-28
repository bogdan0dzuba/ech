import { render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ScrollTabs } from "./ScrollTabs";

// Стрелка исчезает на краю полосы: если она в порядке Tab, фокус клавиатуры падает на body (Issue #885).
describe("вкладки с прокруткой", () => {
  afterEach(() => vi.restoreAllMocks());
  it("стрелки не берут фокус клавиатуры и скрыты от чтения с экрана", () => {
    vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(900);
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(300);
    vi.spyOn(HTMLElement.prototype, "scrollLeft", "get").mockReturnValue(100);
    const { container } = render(<ScrollTabs items={[{ id: "a", label: "А" }, { id: "b", label: "Б" }]} value="a" onChange={() => {}} label="Разделы" idPrefix="t" />);
    const arrows = [...container.querySelectorAll(".stabs-arrow")];
    expect(arrows).toHaveLength(2);
    for (const a of arrows) {
      expect(a.getAttribute("tabindex")).toBe("-1");
      expect(a.getAttribute("aria-hidden")).toBe("true");
    }
  });
});
