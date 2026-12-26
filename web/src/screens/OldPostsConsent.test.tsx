import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { demoOldPosts } from "../api/mockOldPosts";
import { ApiRequestError, type Api, type SiteEditState } from "../api/types";
import { OLD_POSTS_VERSION } from "../oldPosts";
import { OldPostsConsent } from "./OldPostsConsent";

const off = { open: true, enabled: false, allowed: false, auto: false };
const on = { open: true, enabled: true, allowed: true, auto: true };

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
    const { setOldPosts } = show(demoOldPosts({ old: { ...on, auto: false } }), undefined, false);
    fireEvent.click(await screen.findByRole("button", { name: "Выключить правку старых записей" }));
    await waitFor(() => expect(setOldPosts).toHaveBeenCalledWith(false, undefined));
  });

  it("доступ старые записи не открывает: клиенту ничего не показываем", async () => {
    const { getSiteEdit } = show(demoOldPosts({ old: { ...off, open: false } }));
    await waitFor(() => expect(getSiteEdit).toHaveBeenCalled());
    expect(document.querySelector("[data-role=old-posts]")).toBeNull();
  });

  it("разрешал прежний владелец: новый решает сам", async () => {
    show(demoOldPosts({ old: { ...on, allowed: false, auto: false } }));
    expect(await screen.findByText("Разрешить правку старых записей")).toBeTruthy();
  });

  it("принят прежний текст: правка действует, а на заголовки слабых записей просим новое согласие", async () => {
    const { setOldPosts } = show(demoOldPosts({ old: { ...on, auto: false } }));
    expect(await screen.findByText("Разрешите нам улучшать заголовки слабых записей самим.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Выключить правку старых записей" })).toBeTruthy();
    expect(document.body.textContent).not.toContain("улучшаем сами");
    fireEvent.click(screen.getByRole("checkbox", { hidden: true }));
    fireEvent.click(screen.getByText("Разрешить менять заголовки самим"));
    await waitFor(() => expect(setOldPosts).toHaveBeenCalledWith(true, { version: OLD_POSTS_VERSION, site: "https://example.ru" }));
    expect(await screen.findByText(/заголовки слабых записей мы улучшаем сами/)).toBeTruthy();
    expect(screen.queryByText("Разрешить менять заголовки самим")).toBeNull();
  });

  it("отказ сервера виден рядом с кнопкой", async () => {
    show(demoOldPosts({ old: off }), vi.fn(async () => { throw new ApiRequestError("site_changed", 409); }));
    fireEvent.click(await screen.findByRole("checkbox", { hidden: true }));
    fireEvent.click(screen.getByText("Разрешить правку старых записей"));
    expect((await screen.findByRole("alert")).textContent).toContain("Адрес сайта с тех пор изменился");
  });
});
