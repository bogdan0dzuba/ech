import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useHashFold } from "./hashFold";

function Page({ ready }: { ready: boolean }) {
  const fold = useHashFold("part", ready);
  return (
    <div>
      <Link to="#part">К разделу</Link>
      <input aria-label="Адрес" />
      {ready && <details data-testid="part" id="part" ref={fold.ref} open={fold.open} onToggle={fold.onToggle}><summary>Раздел</summary></details>}
    </div>
  );
}

const view = (ready: boolean, at = "/x#part") => {
  const page = (r: boolean) => <MemoryRouter initialEntries={[at]}><Page ready={r} /></MemoryRouter>;
  const { rerender } = render(page(ready));
  return () => rerender(page(true));
};
const wait = (ms: number) => act(() => { vi.advanceTimersByTime(ms); });
const isOpen = () => (screen.getByTestId("part") as HTMLDetailsElement).open;

describe("раздел по ссылке с якорем (решение 1515)", () => {
  const scroll = vi.fn();
  let resize: (() => void)[] = [];
  const shift = () => act(() => resize.forEach((fn) => fn()));
  beforeEach(() => {
    vi.useFakeTimers();
    scroll.mockClear();
    resize = [];
    Element.prototype.scrollIntoView = scroll;
    vi.stubGlobal("ResizeObserver", class {
      constructor(private fn: () => void) {}
      observe() { resize.push(this.fn); }
      disconnect() { resize = resize.filter((fn) => fn !== this.fn); }
    });
  });
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    delete (Element.prototype as Partial<Element>).scrollIntoView;
  });

  it("раздел пришел позже: открыт, стоит у верха и держится, пока экран грузится, но не дольше трех секунд", () => {
    const arrive = view(false);
    wait(5000);
    expect(scroll).not.toHaveBeenCalled();
    arrive();
    wait(50);
    expect(isOpen()).toBe(true);
    expect(scroll).toHaveBeenCalledTimes(1);
    shift();
    expect(scroll).toHaveBeenCalledTimes(2);
    wait(3000);
    shift();
    expect(scroll).toHaveBeenCalledTimes(2);
  });

  it.each(["wheel", "touchStart", "pointerDown", "keyDown"] as const)("человек уже действует (%s), раздел пришел позже: экран не двигается, раздел свернут", (name) => {
    const arrive = view(false);
    fireEvent[name](screen.getByLabelText("Адрес"));
    arrive();
    wait(50);
    shift();
    expect(scroll).not.toHaveBeenCalled();
    expect(isOpen()).toBe(false);
  });

  it("действие при открытом разделе прекращает удержание, раздел остается открытым; повторная ссылка ставит его снова", () => {
    view(true);
    wait(50);
    expect(scroll).toHaveBeenCalledTimes(1);
    fireEvent.wheel(screen.getByLabelText("Адрес"));
    shift();
    expect(scroll).toHaveBeenCalledTimes(1);
    expect(isOpen()).toBe(true);
    fireEvent.click(screen.getByRole("link"));
    wait(50);
    expect(scroll).toHaveBeenCalledTimes(2);
  });

  it("другой якорь раздел не трогает", () => {
    view(true, "/x#other");
    wait(50);
    expect(scroll).not.toHaveBeenCalled();
    expect(isOpen()).toBe(false);
  });
});
