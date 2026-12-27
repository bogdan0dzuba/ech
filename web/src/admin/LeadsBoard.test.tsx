import { act, fireEvent, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { AuditLead } from "../api/types";
import LeadsBoard from "./LeadsBoard";

// Перенос карточки пальцем на телефоне: страница едет туда, куда несут карточку, и не едет навстречу (Issue #1671)
const scrollBy = vi.fn();
const width = window.innerWidth, height = window.innerHeight, at = document.elementFromPoint;
beforeEach(() => {
  vi.useFakeTimers();
  scrollBy.mockClear();
  Object.assign(window, { innerWidth: 390, innerHeight: 800, scrollBy });
  document.elementFromPoint = () => null;
  HTMLElement.prototype.setPointerCapture = vi.fn();
});
afterEach(() => { vi.useRealTimers(); Object.assign(window, { innerWidth: width, innerHeight: height }); document.elementFromPoint = at; });

function carry(fromY: number, phone = true) {
  if (!phone) Object.assign(window, { innerWidth: 1280 });
  const lead = { id: "l1", domain: "a.example", status: "new" } as AuditLead;
  const board = (rows: AuditLead[], busy = false, expired = false) => <LeadsBoard rows={rows.map((l) => ({ lead: l, expired }))} counts={{ new: 1, in_work: 0, done: 0 } as never} busy={busy} hint="" onAdvance={vi.fn()} card={(_, grip) => grip} />;
  const { rerender } = render(board([lead]));
  const grip = document.querySelector(".lead-grip")!;
  const send = (type: string, y: number) => fireEvent(grip, Object.assign(new MouseEvent(type, { bubbles: true, clientX: 20, clientY: y, button: 0 }), { pointerId: 1, isPrimary: true }));
  send("pointerdown", fromY);
  const rides = () => { scrollBy.mockClear(); act(() => { vi.advanceTimersByTime(160); }); return scrollBy.mock.calls.length > 0; };
  /** Донести до y и замереть: сколько точек проехала страница. */
  return { to: (y: number) => { send("pointermove", y); scrollBy.mockClear(); act(() => { vi.advanceTimersByTime(160); }); return scrollBy.mock.calls.reduce((n, [, dy]) => n + (dy as number), 0); }, drop: () => { send("pointerup", 0); }, lead, rides, show: (rows: AuditLead[], busy?: boolean, expired?: boolean) => rerender(board(rows, busy, expired)) };
}

it("палец замер у нижнего края: страница едет дальше, дрожание ее не останавливает; отпустили: стоит", () => {
  const { to, drop } = carry(400);
  expect(to(760)).toBeGreaterThan(0);
  expect(to(758)).toBeGreaterThan(0);
  drop();
  scrollBy.mockClear();
  act(() => { vi.advanceTimersByTime(160); });
  expect(scrollBy).not.toHaveBeenCalled();
});

it("карточку взяли у верхнего края и несут вниз: страница вверх не едет; понесли вверх: едет", () => {
  const { to } = carry(80);
  expect(to(130)).toBe(0);
  expect(to(400)).toBe(0);
  expect(to(120)).toBeLessThan(0);
  expect(to(140)).toBe(0); // развернулись вниз
});

it("на компьютере этапы рядом: страница стоит", () => {
  expect(carry(400, false).to(790)).toBe(0);
});

it.each([["карточка ушла из списка", [], false, false], ["коллега сменил этап", [{ status: "in_work" }], false, false], ["заявка занята", [{}], true, false], ["срок заявки истек", [{}], false, true]] as const)("палец у края, а %s: страница встает, новый перенос начинается", (_, rows, busy, expired) => {
  const { to, rides, show, lead } = carry(400);
  expect(to(760)).toBeGreaterThan(0);
  show(rows.map((r) => ({ ...lead, ...r })), busy, expired);
  expect(rides()).toBe(false);
  show([lead]);
  expect(rides()).toBe(false);
  const send = (type: string, y: number) => fireEvent(document.querySelector(".lead-grip")!, Object.assign(new MouseEvent(type, { bubbles: true, clientX: 20, clientY: y, button: 0 }), { pointerId: 2, isPrimary: true }));
  send("pointerdown", 400);
  send("pointermove", 760);
  expect(rides()).toBe(true);
});
