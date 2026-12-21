import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { createMockApi } from "../../api/mock";
import { ApiRequestError, type Api, type ArticleVariant } from "../../api/types";
import { SessionProvider, useSession } from "../../auth/session";
import ArticleView from "../ArticleView";

const variant = (channel: string): ArticleVariant => ({
  channel, body: "Расчет воздухообмена\n{{article_url}}", content_sha256: `hash-${channel}`,
  approved: false, mode: "auto", status: "pending", can_approve: true, can_decline: true, can_request_revision: true,
});

function Ready() {
  return useSession().state.status === "ready" ? <ArticleView /> : null;
}

function setup(scenario = "connected", promotion = "", configure?: (api: Api) => Api) {
  const data = new Map<string, string>();
  const storage = { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v), removeItem: (k: string) => void data.delete(k), clear: () => data.clear(), key: () => null, length: 0 } as Storage;
  const base = createMockApi(storage, `?mock=${scenario}&mock_login=1${promotion ? "&mock_promotion=" + promotion : ""}`);
  const api: Api = { ...base, getArticle: async (id) => {
    const a = await base.getArticle(id);
    a.variants ??= [variant("tg"), variant("vk")];
    return a;
  } };
  return render(<ApiProvider api={configure ? configure(api) : api}><SessionProvider><MemoryRouter initialEntries={["/articles/a1"]}><Routes><Route path="/articles/:id" element={<Ready />} /></Routes></MemoryRouter></SessionProvider></ApiProvider>);
}

describe("согласование анонсов", () => {
  it("показывает текст отдельно и отправляет оба хеша", async () => {
    const calls: unknown[] = [];
    setup("connected", "", (api) => ({ ...api, decideArticleVariant: async (id, ch, d) => { calls.push([id, ch, d]); return api.decideArticleVariant(id, ch, d); } }));
    await screen.findByRole("button", { name: "Telegram" });
    await userEvent.click(screen.getByRole("button", { name: "Telegram" }));
    expect(screen.getByText(/Расчет воздухообмена\s+ссылка на статью/)).toBeTruthy();
    expect(screen.getByText("На согласовании")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Утвердить анонс" }));
    await screen.findByText("Анонс утвержден");
    expect(calls).toEqual([["a1", "tg", { decision: "approve", content_sha256: "hash-tg", article_sha256: "mock-a1-v1" }]]);
    await userEvent.click(screen.getByRole("button", { name: "ВКонтакте" }));
    expect(screen.getByRole("button", { name: "Утвердить анонс" })).toBeTruthy();
  });

  it("предупреждает перед отказом и убирает только выбранный канал", async () => {
    setup();
    await screen.findByRole("button", { name: "Telegram" });
    await userEvent.click(screen.getByRole("button", { name: "Telegram" }));
    await userEvent.click(screen.getByRole("button", { name: "Не публиковать в этом канале" }));
    expect(screen.getByText(/необратимо/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить отказ" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Telegram" })).toBeNull());
    expect(screen.getByRole("button", { name: "ВКонтакте" })).toBeTruthy();
  });

  it.each([["member", ""], ["connected", "paused"]])("скрывает действия для %s / %s", async (scenario, promotion) => {
    setup(scenario, promotion);
    await screen.findByRole("button", { name: "Telegram" });
    await userEvent.click(screen.getByRole("button", { name: "Telegram" }));
    expect(screen.queryByRole("button", { name: "Утвердить анонс" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Не публиковать в этом канале" })).toBeNull();
  });

  it("при конфликте загружает свежую карточку", async () => {
    const reload = vi.fn();
    setup("connected", "", (api) => ({ ...api, getArticle: async (id) => { reload(); return api.getArticle(id); }, decideArticleVariant: async () => { throw new ApiRequestError("stale_version", 409); } }));
    await screen.findByRole("button", { name: "Telegram" });
    await userEvent.click(screen.getByRole("button", { name: "Telegram" }));
    await userEvent.click(screen.getByRole("button", { name: "Утвердить анонс" }));
    await screen.findByText(/Состояние статьи или анонса изменилось/);
    await waitFor(() => expect(reload.mock.calls.length).toBeGreaterThan(1));
  });

  it("учитывает запрет действий сервера", async () => {
    setup("connected", "", (api) => ({ ...api, getArticle: async (id) => {
      const a = await api.getArticle(id);
      a.variants = [ { ...variant("tg"), can_approve: false, can_decline: false, mode: "manual" } ];
      return a;
    } }));
    await screen.findByRole("button", { name: "Telegram" });
    await userEvent.click(screen.getByRole("button", { name: "Telegram" }));
    expect(screen.getByText(/Режим площадки: ручной/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Утвердить анонс" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Не публиковать в этом канале" })).toBeNull();
  });
});

it("показывает прогнозную ссылку и сохраняет запрос правок только выбранного анонса", async () => {
  setup("connected", "", (api) => ({ ...api, getArticle: async (id) => {
    const a = await api.getArticle(id);
    if (a.variants?.[0]) Object.assign(a.variants[0], { preview_body: "https://example.org/a?utm_source=tg", preview_estimated: true });
    return a;
  } }));
  await screen.findByRole("button", { name: "Telegram" });
  await userEvent.click(screen.getByRole("button", { name: "Telegram" }));
  expect(screen.getByText(/utm_source=tg/)).toBeTruthy();
  expect(screen.getByText(/Ссылка прогнозная/)).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "Попросить правки" }));
  await userEvent.click(screen.getByRole("button", { name: "Подтвердить запрос правок" }));
  await screen.findByText("Правки запрошены");
  await userEvent.click(screen.getByRole("button", { name: "ВКонтакте" }));
  expect(screen.queryByText("Правки запрошены")).toBeNull();
});

it("блокирует смену вкладки до завершения решения", async () => {
  let release: (() => void) | undefined;
  setup("connected", "", (api) => ({ ...api, decideArticleVariant: async (id, channel, d) => {
    const result = await api.decideArticleVariant(id, channel, d);
    await new Promise<void>((resolve) => { release = resolve; });
    return result;
  } }));
  await screen.findByRole("button", { name: "Telegram" });
  await userEvent.click(screen.getByRole("button", { name: "Telegram" }));
  await userEvent.click(screen.getByRole("button", { name: "Утвердить анонс" }));
  await waitFor(() => expect(release).toBeDefined());
  expect(screen.getByRole("button", { name: "ВКонтакте" })).toHaveProperty("disabled", true);
  expect(screen.getByRole("button", { name: "Статья" })).toHaveProperty("disabled", true);
  release?.();
  await screen.findByText("Анонс утвержден");
  await waitFor(() => expect(screen.getByRole("button", { name: "ВКонтакте" })).toHaveProperty("disabled", false));
});

it("демо содержит три анонса и сохраняет отказ после повторного открытия", async () => {
  const data = new Map<string, string>();
  const storage = { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v), removeItem: (k: string) => void data.delete(k), clear: () => data.clear(), key: () => null, length: 0 } as Storage;
  const api = createMockApi(storage, "?mock=connected&mock_variants=1&mock_login=1");
  const a = await api.getArticle("a1");
  expect(a.variants?.map((v) => v.channel)).toEqual(["tg", "vk", "dzen"]);
  await api.decideArticleVariant(a.id, "tg", { decision: "decline", content_sha256: a.variants![0].content_sha256, article_sha256: a.content_sha256 });
  const reopened = createMockApi(storage, "?mock=connected&mock_variants=1&mock_login=1");
  expect((await reopened.getArticle("a1")).variants?.map((v) => v.channel)).toEqual(["vk", "dzen"]);
});
