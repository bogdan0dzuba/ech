import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { createHttpApi } from "../api/client";
import { ApiProvider } from "../api/context";
import { demoEdit, demoPageEdit, demoPageLift, demoReadPage } from "../api/mockPageEdit";
import { demoPageMerge } from "../api/mockPageMerge";
import { demoOldPosts } from "../api/mockOldPosts";
import { demoWebmasterDetails } from "../api/mockWebmasterDetails";
import type { Api, PageEditState } from "../api/types";
import ClientPagesPanel from "./ClientPages";

const proposed = demoEdit({ id: "p1", status: "proposed", pr_url: null, can_approve: true, can_reject: true, can_rollback: false });

function show(first: PageEditState) {
  const pages = {
    getPageLift: vi.fn(async () => demoPageLift({ pages: [], items: [] })),
    getPageEdit: vi.fn(async () => first),
    readPageForEdit: vi.fn(async (url: string) => demoReadPage(url)),
    approvePageEdit: vi.fn(async () => demoPageEdit()),
    actPageEdit: vi.fn(async () => demoPageEdit()),
  };
  // те же действия своего кабинета: отсюда они вызываться не должны
  const own = { getPageEdit: vi.fn(), approvePageEdit: vi.fn(), setPageEditPermission: vi.fn() };
  const clientPageEdit = vi.fn(() => pages);
  const clientPageMerge = vi.fn(() => ({ getPageMerge: vi.fn(async () => demoPageMerge({ available: false, items: [] })) }));
  render(<MemoryRouter><ApiProvider api={{ ...own, clientPageEdit, clientPageMerge, listManualMarks: async () => [], getClientWebmasterDetails: async () => demoWebmasterDetails("без-данных"), clientOldPosts: () => ({ getOldPosts: async () => demoOldPosts({ reason: "not_wordpress" }) }) } as unknown as Api}><ClientPagesPanel clientId="c1" name="Кухни" onClose={() => {}} /></ApiProvider></MemoryRouter>);
  return { pages, own, clientPageEdit };
}

describe("Правка страниц в карточке клиента", () => {
  it("клиент разрешил: сотрудник согласует правку этого клиента, а не своего кабинета", async () => {
    const { pages, own, clientPageEdit } = show(demoPageEdit({ edits: [proposed] }));
    fireEvent.click(await screen.findByRole("button", { name: "Согласовать и внести на сайт" }));
    await waitFor(() => expect(pages.approvePageEdit).toHaveBeenCalledWith("p1", proposed.preview_sha));
    expect(clientPageEdit).toHaveBeenCalledWith("c1");
    expect(own.getPageEdit).not.toHaveBeenCalled();
    expect(own.approvePageEdit).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Выключить правку страниц" })).toBeNull();
  });

  it.each([[false, "Правка страниц у клиента выключена."], [true, "согласует ее только владелец проекта"]] as const)("не разрешил (включено: %s): просьба к клиенту, кнопок записи и галочки нет", async (enabled, text) => {
    show(demoPageEdit({ enabled, staff: false, edits: [proposed, demoEdit({ can_rollback: true })] }));
    expect((await screen.findByText(/Попросите его один раз/)).textContent).toContain(text);
    for (const name of ["Согласовать и внести на сайт", "Вернуть прежний текст", "Разрешить правку страниц", "Выключить правку страниц"]) expect(screen.queryByRole("button", { name })).toBeNull();
    expect(screen.queryByRole("form")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("репозиторий не подключен: сказано, а не пусто; ссылки в свой кабинет нет", async () => {
    show(demoPageEdit({ available: false, reason: "no_access", enabled: false, edits: [] }));
    expect(await screen.findByText(/Нет доступа к репозиторию сайта/)).toBeTruthy();
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("право сотрудника берется только из явного ответа сервера", async () => {
    let body: unknown = demoPageEdit();
    const api = createHttpApi("https://api.example", (async () => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } })) as unknown as typeof fetch);
    expect((await api.getPageEdit()).staff).toBe(true);
    for (const staff of [false, undefined, "true"]) {
      body = { ...demoPageEdit(), staff };
      expect((await api.getPageEdit()).staff).toBe(false);
    }
  });

  it("запросы идут в админку по id клиента", async () => {
    const calls: string[] = [];
    const fake = vi.fn(async (url: string, init?: RequestInit) => { calls.push(`${init?.method} ${new URL(url).pathname}`); return new Response(JSON.stringify(demoPageEdit()), { status: 200, headers: { "Content-Type": "application/json" } }); });
    const api = createHttpApi("https://api.example", fake as unknown as typeof fetch);
    const pages = api.clientPageEdit("c/1");
    const base = "/api/admin/clients/c%2F1/page-edit";
    await pages.getPageEdit(); await pages.autoPageLink("u"); await pages.approvePageLinks([]); await pages.approvePageEdit("e1", "s"); await pages.actPageEdit("e1", "rollback");
    expect(calls).toEqual([`GET ${base}`, `POST ${base}/links/auto`, `POST ${base}/links/approve`, `POST ${base}/e1/approve`, `POST ${base}/e1/rollback`]);
    calls.length = 0;
    await api.getPageEdit(); await api.proposePageLink({ url: "u", source: "s", file_sha: "f", mode: "wrap", at: 1, text: "t" });
    expect(calls).toEqual(["GET /api/site/page-edit", "POST /api/site/page-edit/links/proposals"]);
  });
});
