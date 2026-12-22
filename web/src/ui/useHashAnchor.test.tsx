import { act, render } from "@testing-library/react";
import { useRef } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useHashAnchor } from "./useHashAnchor";

function Card({ ready }: { ready: boolean }) {
  const root = useRef<HTMLElement>(null);
  useHashAnchor("#card", root, ready);
  return <section ref={root}>карточка</section>;
}

function setup(path = "/connect#card") {
  vi.useFakeTimers();
  const grow: (() => void)[] = [];
  const disconnect = vi.fn();
  vi.stubGlobal("ResizeObserver", class {
    constructor(cb: () => void) { grow.push(cb); }
    observe() {}
    disconnect = disconnect;
  });
  const scroll = vi.fn();
  Element.prototype.scrollIntoView = scroll;
  const view = render(<MemoryRouter initialEntries={[path]}><Card ready /></MemoryRouter>);
  const reload = (ready: boolean) => view.rerender(<MemoryRouter initialEntries={[path]}><Card ready={ready} /></MemoryRouter>);
  return { scroll, disconnect, grow, reload };
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
});

describe("переход по ссылке на карточку", () => {
  it("отпускает через 5 секунд, и повторная загрузка карточки страницу не двигает", () => {
    const { scroll, disconnect, reload } = setup();
    act(() => { vi.advanceTimersByTime(5000); });
    expect(disconnect).toHaveBeenCalled();
    const calls = scroll.mock.calls.length;
    reload(false);
    reload(true);
    act(() => { vi.advanceTimersByTime(100); });
    expect(scroll.mock.calls.length).toBe(calls);
  });

  it("без такого якоря в адресе ничего не прокручивает", () => {
    const { scroll } = setup("/connect");
    act(() => { vi.advanceTimersByTime(100); });
    expect(scroll).not.toHaveBeenCalled();
  });
});
