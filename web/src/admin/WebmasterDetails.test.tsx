import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { createHttpApi } from "../api/client";
import { ApiProvider } from "../api/context";
import { demoWebmasterRaw } from "../api/mockWebmasterDetails";
import type { Api } from "../api/types";
import { normalizeWebmasterDetails } from "../api/webmasterDetails";
import WebmasterDetailsPanel from "./WebmasterDetails";

type Raw = ReturnType<typeof demoWebmasterRaw>;

function show(raw: unknown) {
  const getClientWebmasterDetails = vi.fn(async () => normalizeWebmasterDetails(raw));
  const view = render(<ApiProvider api={{ getClientWebmasterDetails } as unknown as Api}><WebmasterDetailsPanel clientId="c1" /></ApiProvider>);
  return { view, getClientWebmasterDetails };
}

/** Демо-ответ c1 с заменой одного вида. */
function with_(kind: keyof Raw["kinds"], over: object): unknown {
  const raw = demoWebmasterRaw("c1");
  return { ...raw, kinds: { ...raw.kinds, [kind]: { ...raw.kinds[kind], ...over } } };
}

const page = () => document.querySelector("[data-role=webmaster-details]")!.textContent!;

describe("Подробности Вебмастера в карточке клиента", () => {
  it("проблемы, исключенные страницы и ссылки этого клиента", async () => {
    const { getClientWebmasterDetails } = show(demoWebmasterRaw("c1"));
    expect(await screen.findByText("Страницы отвечают ошибками сервера 5xx")).toBeTruthy();
    expect(getClientWebmasterDetails).toHaveBeenCalledWith("c1");
    // непроверенная проблема показана, но в число найденных не входит
    expect(screen.getByRole("heading", { name: "Проблемы сайта: 2" })).toBeTruthy();
    expect(screen.getByText("Яндекс еще не проверил")).toBeTruthy();
    // вернувшаяся в поиск страница не числится исключенной
    expect(screen.getByText("Страницы вне поиска: 3")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "https://echo-ai.tech/blog/" })).toBeNull();
    expect(screen.getByText("Может быть так задумано")).toBeTruthy();
    expect(screen.getByText("Внешние ссылки на сайт: 5")).toBeTruthy();
    // чужой адрес не становится ссылкой
    expect(screen.getByText("https://catalog.example/companies/echo-ai").closest("a")).toBeNull();
  });

  it("данных нет: так и сказано, без нулей и пустых списков", async () => {
    show(demoWebmasterRaw("c9"));
    expect(await screen.findByText("Нет данных. Сайт в Яндекс Вебмастере у клиента не подключен.")).toBeTruthy();
    expect(page()).not.toMatch(/: 0|не нашел|нет исключенных/);
  });

  it("вид еще не получали: «нет данных», а не ноль", async () => {
    show(with_("events", { status: "no_data", items: null, fetched_at: null }));
    expect(await screen.findByText("Страницы вне поиска: нет данных")).toBeTruthy();
    expect(page()).not.toContain("Среди примеров нет исключенных страниц");
    expect(page()).toContain("Нет данных: еще не получали.");
    expect(page()).not.toContain("Яндекс не ответил");
  });

  it("Вебмастер подключен, но сбора еще не было: не называется неподключенным", async () => {
    show({ ...demoWebmasterRaw("c9"), host_id: "h" });
    expect(await screen.findByText("Нет данных. Яндекс Вебмастер подключен, первый сбор еще не прошел.")).toBeTruthy();
  });

  it("старый и неполный снимок так и помечены", async () => {
    show(with_("diagnostics", { stale_reason: "old", truncated: true }));
    expect(await screen.findByText("Данные Яндекса от 18.12.2026, старше 7 дней. Прочитано не все, что есть у Яндекса.")).toBeTruthy();
  });

  it("сбой без прежних данных называет причину и не говорит, что проблем нет", async () => {
    show(with_("diagnostics", { status: "error", error: "forbidden", items: null }));
    expect(await screen.findByRole("heading", { name: "Проблемы сайта: нет данных" })).toBeTruthy();
    expect(page()).toContain("Яндекс не дал право читать эти данные.");
    expect(page()).not.toContain("Яндекс не нашел проблем");
  });

  it("сбой поверх прежних данных: данные с датой и предупреждение", async () => {
    show(with_("diagnostics", { status: "error", error: "token_rejected", attempted_at: "2026-12-20T03:00:00+00:00" }));
    expect(await screen.findByText(/Последнее чтение 20\.12\.2026 не удалось/)).toBeTruthy();
    expect(page()).toContain("Ниже данные от 18.12.2026");
    expect(screen.getByText("Страницы отвечают ошибками сервера 5xx")).toBeTruthy();
  });

  it("неразобранная запись не дает сказать «проблем нет»; чужой и старый снимок помечены", async () => {
    show(with_("diagnostics", { items: { problems: [], bad_codes: 1 }, stale_reason: "other_host" }));
    expect(await screen.findByText(/Не разобрали записей Яндекса: 1/)).toBeTruthy();
    expect(page()).toContain("не к нынешнему сайту");
    expect(page()).not.toContain("Яндекс не нашел проблем");
  });

  it("пустой ряд ссылок это нет данных, настоящий ноль это 0", async () => {
    const { view } = show(with_("links_history", { items: { points: [] } }));
    expect(await screen.findByText("Внешние ссылки на сайт: нет данных")).toBeTruthy();
    view.unmount();
    show(with_("links_history", { items: { points: [{ date: "2026-12-18", value: 0 }] } }));
    expect(await screen.findByText("Внешние ссылки на сайт: 0")).toBeTruthy();
  });

  it("длинный список свернут до десяти и раскрывается", async () => {
    const rows = Array.from({ length: 12 }, (_, i) => ({ url: `https://echo-ai.tech/p${i}`, event: "REMOVED_FROM_SEARCH", reason: null }));
    show(with_("events", { items: { rows } }));
    fireEvent.click(await screen.findByRole("button", { name: "Показать все: 12" }));
    expect(screen.getByRole("link", { name: "https://echo-ai.tech/p11" })).toBeTruthy();
  });

  it("непонятный ответ это ошибка, а не пустой блок; повтор запрашивает снова", async () => {
    const getClientWebmasterDetails = vi.fn(async () => normalizeWebmasterDetails({ host_id: "h", kinds: {} }));
    render(<ApiProvider api={{ getClientWebmasterDetails } as unknown as Api}><WebmasterDetailsPanel clientId="c1" /></ApiProvider>);
    expect(await screen.findByText("Не удалось загрузить данные Яндекса")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(getClientWebmasterDetails).toHaveBeenCalledTimes(2));
  });

  it("запрос идет в админку по id клиента", async () => {
    const calls: string[] = [];
    const fake = vi.fn(async (url: string, init?: RequestInit) => { calls.push(`${init?.method} ${new URL(url).pathname}`); return new Response(JSON.stringify(demoWebmasterRaw("c1")), { status: 200, headers: { "Content-Type": "application/json" } }); });
    await createHttpApi("https://api.example", fake as unknown as typeof fetch).getClientWebmasterDetails("c/1");
    expect(calls).toEqual(["GET /api/admin/clients/c%2F1/webmaster-details"]);
  });
});
