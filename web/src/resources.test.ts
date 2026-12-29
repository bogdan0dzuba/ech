// @vitest-environment node
import { describe, expect, it } from "vitest";
import { isFit, resourceKind, splitResources } from "./resources";

const fit = { id: "a", fits: true };
const foreign = { id: "b", fits: false };
const unchecked = { id: "c", fits: null };
const taken = { id: "d", fits: true, in_other_project: { name: "Лида" } };

describe("resourceKind", () => {
  it("подходит, чужой, непроверенный, занят другим проектом", () => {
    expect(resourceKind(fit)).toBe("fit");
    expect(resourceKind(foreign)).toBe("foreign");
    expect(resourceKind(unchecked)).toBe("unchecked");
    expect(resourceKind(taken)).toBe("in_other_project");
  });
  it("чужой по адресу остается чужим, даже если он занят другим проектом", () => {
    expect(resourceKind({ fits: false, in_other_project: { name: "Лида" } })).toBe("foreign");
  });
  it("ресурс GA4 с fits null и в другом проекте показывается как занятый, не выбирается", () => {
    expect(resourceKind({ fits: null, in_other_project: { name: "Лида" } })).toBe("in_other_project");
    expect(isFit({ fits: null, in_other_project: { name: "Лида" } })).toBe(false);
  });
  it("ответ без fits (сервер старее кабинета): прежний признак suggested, решает сервер при сохранении", () => {
    expect(resourceKind({})).toBe("fit");
    expect(resourceKind({ suggested: true })).toBe("fit");
    expect(resourceKind({ suggested: false })).toBe("foreign");
  });
});

describe("splitResources", () => {
  it("по умолчанию видны только подходящие и занятые; чужие и непроверенные скрыты", () => {
    const r = splitResources([fit, foreign, unchecked, taken]);
    expect(r.list.map((x) => x.id)).toEqual(["a", "d"]);
    expect(r.hidden.map((x) => x.id)).toEqual(["b", "c"]);
    expect(r.pickable.map((x) => x.id)).toEqual(["a"]);
    expect(r.stale).toEqual([]);
  });
  it("единственный подходящий определяется, два подходящих или занятый не предвыбираются", () => {
    expect(splitResources([fit, foreign]).sole?.id).toBe("a");
    expect(splitResources([fit, { id: "e", fits: true }]).sole).toBeNull();
    expect(splitResources([taken, foreign]).sole).toBeNull();
    expect(splitResources([foreign, unchecked]).sole).toBeNull();
  });
  it("условие экрана (сайт не подтвержден) выводит ресурс из выбираемых, но не из видимых", () => {
    const r = splitResources([{ id: "a", fits: true, verified: false }], () => false, (x) => x.verified);
    expect(r.list).toHaveLength(1);
    expect(r.pickable).toEqual([]);
    expect(r.sole).toBeNull();
  });
  it("сохраненный чужой выбор не снимается молча: он в stale, а не скрыт", () => {
    const r = splitResources([{ id: "b", fits: false, selected: true }, fit]);
    expect(r.stale.map((x) => x.id)).toEqual(["b"]);
    expect(r.hidden).toEqual([]);
    expect(r.sole?.id).toBe("a");
    expect(splitResources([foreign, fit], (x) => x.id === "b").stale.map((x) => x.id)).toEqual(["b"]);
  });
  it("checkUncheckedOnSave: непроверенный не выбранный раньше уходит в tryable, не в hidden; чужой и занятый как прежде (Issue #704)", () => {
    const r = splitResources([fit, foreign, unchecked, taken, { id: "u2", fits: null, in_other_project: { name: "Лида" } }], () => false, () => true, { checkUncheckedOnSave: true });
    expect(r.tryable.map((x) => x.id)).toEqual(["c"]);
    expect(r.hidden.map((x) => x.id)).toEqual(["b"]);
    expect(r.list.map((x) => x.id)).toEqual(["a", "d", "u2"]); // занятый другим проектом, даже непроверенный, не пробуется
    expect(r.pickable.map((x) => x.id)).toEqual(["a"]);
    expect(r.sole?.id).toBe("a"); // tryable предвыбор не ломает и сам не предвыбирается
    expect(splitResources([unchecked], () => false, () => true, { checkUncheckedOnSave: true }).sole).toBeNull();
  });
  it("без опции tryable пуст, как раньше", () => {
    expect(splitResources([unchecked]).tryable).toEqual([]);
  });
  it("сохраненный и непроверяемый остается в списке, но не выбирается", () => {
    const r = splitResources([{ id: "c", fits: null, selected: true }]);
    expect(r.list.map((x) => x.id)).toEqual(["c"]);
    expect(r.pickable).toEqual([]);
    expect(r.hidden).toEqual([]);
  });
  it("пустой ответ", () => {
    expect(splitResources([])).toEqual({ list: [], pickable: [], hidden: [], stale: [], tryable: [], asked: [], sole: null });
  });
  it("по визитам: выбирается только человеком, занятый другим проектом нет, без ответа Метрики не «чужой»", () => {
    const r = splitResources([
      { id: "v", fits: false, by_data: true },
      { id: "busy", fits: false, by_data: true, in_other_project: { name: "Лида" } },
      { id: "silent", fits: false, by_data: null },
      { id: "no", fits: false, by_data: false },
    ]);
    const ids = (xs: { id: string }[]) => xs.map((x) => x.id);
    expect([ids(r.asked), ids(r.pickable), ids(r.list), ids(r.hidden), r.sole]).toEqual([["v"], ["v"], ["busy"], ["silent", "no"], null]);
    expect(resourceKind({ fits: false, by_data: null })).toBe("unchecked");
    expect(ids(splitResources([{ id: "v", fits: false, by_data: true, selected: true }]).stale)).toEqual([]);
  });
});
