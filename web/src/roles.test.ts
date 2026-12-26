import { describe, expect, it } from "vitest";
import type { Me } from "./api/types";
import { clientDecides, decides, isSeat } from "./roles";

const me = (membership_role: string, over: Partial<Me> = {}) => ({ membership_role, ...over }) as unknown as Me;
const all = (m: Me) => [decides(m), clientDecides(m), isSeat(m)];
const support = { expires_at: "2026-12-27T00:00:00Z" } as Me["support"];

describe("кто согласует (Issue #1671)", () => {
  it.each([
    ["владелец своего кабинета", me("owner", { decides: true }), [true, false, false]],
    ["сотрудник, клиент уже вошел", me("owner", { decides: false }), [false, true, false]],
    ["вошедший клиент", me("member", { decides: true }), [true, false, true]],
    ["читатель чужого кабинета", me("member", { decides: false }), [false, false, false]],
    ["старый ответ без поля, владелец", me("owner"), [true, false, false]],
    ["старый ответ без поля, участник", me("member"), [false, false, false]],
    ["поддержка в кабинете", me("owner", { decides: true, support }), [false, false, false]],
  ])("%s", (_name, m, want) => expect(all(m)).toEqual(want));
});
