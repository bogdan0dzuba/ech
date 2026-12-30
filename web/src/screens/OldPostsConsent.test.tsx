import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { demoOldPosts } from "../api/mockOldPosts";
import { ApiRequestError, type Api, type SiteEditState } from "../api/types";
import { OLD_POSTS_VERSION } from "../oldPosts";
import { OldPostsConsent } from "./OldPostsConsent";

const off = { open: true, enabled: false, allowed: false, auto: false, text: false, retire: "permission_off", current: false };
const on = { open: true, enabled: true, allowed: true, auto: true, text: true, retire: null, current: true };

function show(first: SiteEditState, setOldPosts = vi.fn(async (enabled: boolean) => demoOldPosts({ old: enabled ? on : off })), may?: boolean) {
  const getSiteEdit = vi.fn(async () => first);
  render(<MemoryRouter><ApiProvider api={{ getSiteEdit, setOldPosts } as unknown as Api}><OldPostsConsent may={may} /></ApiProvider></MemoryRouter>);
  return { getSiteEdit, setOldPosts };
}

describe("Разрешение на старые записи", () => {
  it("по умолчанию выключено; включается галочкой, с версией текста и сайтом; потом выключается", async () => {
    const { setOldPosts } = show(demoOldPosts({ old: off }));
    const button = (await screen.findByText("Разрешить правку старых записей")) as HTMLButtonElement;
    const box = screen.getByRole("checkbox", { hidden: true }) as HTMLInputElement;
    expect([box.checked, button.disabled]).toEqual([false, true]);
    fireEvent.click(box);
    fireEvent.click(button);
    await waitFor(() => expect(setOldPosts).toHaveBeenCalledWith(true, { version: OLD_POSTS_VERSION, site: "https://example.ru" }));
    fireEvent.click(await screen.findByRole("button", { name: "Выключить правку старых записей" }));
    await waitFor(() => expect(setOldPosts).toHaveBeenLastCalledWith(false, undefined));
  });

  it("клиент вошел в кабинет: сотрудник может только выключить (Issue #1671)", async () => {
    show(demoOldPosts({ old: off }), undefined, false);
    expect(await screen.findByText(/правку старых записей может только клиент/)).toBeTruthy();
    expect(screen.queryByText("Разрешить правку старых записей")).toBeNull();
    cleanup();
    const { setOldPosts } = show(demoOldPosts({ old: { ...on, auto: false, text: false, current: false } }), undefined, false);
    fireEvent.click(await screen.findByRole("button", { name: "Выключить правку старых записей" }));
    await waitFor(() => expect(setOldPosts).toHaveBeenCalledWith(false, undefined));
  });

  it("доступ старые записи не открывает: клиенту ничего не показываем", async () => {
    const { getSiteEdit } = show(demoOldPosts({ old: { ...off, open: false } }));
    await waitFor(() => expect(getSiteEdit).toHaveBeenCalled());
    expect(document.querySelector("[data-role=old-posts]")).toBeNull();
  });

  it("разрешал прежний владелец: новый решает сам", async () => {
    show(demoOldPosts({ old: { ...on, allowed: false, auto: false, text: false, current: false } }));
    expect(await screen.findByText("Разрешить правку старых записей")).toBeTruthy();
  });

  it("разрешал до объединения статей: просим только его, прежнее действует", async () => {
    const { setOldPosts } = show(demoOldPosts({ old: { ...on, retire: "retire_permission", current: false } }));
    expect(await screen.findByText(/Разрешите нам объединять похожие старые статьи/)).toBeTruthy();
    expect(screen.getByText(/он же переписывает слабые статьи/).textContent).not.toContain("объединяет");
    expect(screen.getByText(/постоянная переадресация/)).toBeTruthy();
    fireEvent.click(screen.getByRole("checkbox", { hidden: true }));
    fireEvent.click(screen.getByText("Разрешить"));
    await waitFor(() => expect(setOldPosts).toHaveBeenCalledWith(true, { version: OLD_POSTS_VERSION, site: "https://example.ru" }));
    expect(await screen.findByText(/и объединяет похожие/)).toBeTruthy();
  });

  it("принят прежний текст: правка действует, а на новый текст статей просим новое согласие", async () => {
    const { setOldPosts } = show(demoOldPosts({ old: { ...on, text: false, current: false } }));
    expect(await screen.findByText(/Разрешите нам переписывать и объединять слабые старые статьи/)).toBeTruthy();
    expect(screen.getByText(/заголовки слабых записей мы улучшаем сами/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Выключить правку старых записей" })).toBeTruthy();
    expect(document.body.textContent).not.toContain("он же переписывает");
    fireEvent.click(screen.getByRole("checkbox", { hidden: true }));
    fireEvent.click(screen.getByText("Разрешить"));
    await waitFor(() => expect(setOldPosts).toHaveBeenCalledWith(true, { version: OLD_POSTS_VERSION, site: "https://example.ru" }));
    expect(await screen.findByText(/он же переписывает слабые статьи/)).toBeTruthy();
    expect(screen.queryByText("Разрешить")).toBeNull();
  });

  it("отказ сервера виден рядом с кнопкой", async () => {
    show(demoOldPosts({ old: off }), vi.fn(async () => { throw new ApiRequestError("site_changed", 409); }));
    fireEvent.click(await screen.findByRole("checkbox", { hidden: true }));
    fireEvent.click(screen.getByText("Разрешить правку старых записей"));
    expect((await screen.findByRole("alert")).textContent).toContain("Адрес сайта с тех пор изменился");
  });
});
