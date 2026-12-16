import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { normalizeAdminAttention } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type AdminAttention, type AdminAttentionArticle, type AdminAttentionPublication, type Api } from "../api/types";
import * as ledger from "./ledger";
import Attention from "./Attention";
import { REAUTH_TEXT } from "./totp";

let role = "super_admin";
vi.mock("../auth/session", () => ({
  useMe: () => ({ platform_role: role }),
  useSessionOptional: () => null,
}));

const pub = (over: Partial<AdminAttentionPublication> = {}): AdminAttentionPublication => ({
  id: "p1", client_id: "c1", client_name: "Кухни на заказ", client_slug: "c-aaa", site_url: "https://kitchens.example", article_id: "a1", article_slug: "stoleshnitsa", title: "Как выбрать столешницу",
  channel: "site", status: "unknown", reason: "pr_state_unknown", needs_human: true, maybe_posted: true, attempts: 1, attempt_started_at: "2026-12-14T09:00:00Z", updated_at: "2026-12-14T09:10:00Z",
  url: "https://github.com/x/y/pull/1", actions: ["published", "not_published", "failed", "retry"], ...over,
});
const art = (over: Partial<AdminAttentionArticle> = {}): AdminAttentionArticle => ({
  id: "a9", client_id: "c1", client_name: "Кухни на заказ", client_slug: "c-aaa", slug: "fasady", title: "Цены на фасады", status: "revision_requested", comment: "Первая строка\nВторая строка", comment_pii: [], content_sha256: "a".repeat(64), updated_at: "2026-12-15T09:00:00Z", ...over,
});
const data = (publications: AdminAttentionPublication[], articles: AdminAttentionArticle[] = []): AdminAttention => ({
  publications, articles, limit: 200, counts: { unknown: 0, unknown_needs_human: 0, failed: 0, awaiting_needs_human: 0, revision_requested: 0, rejected: 0 },
});

function show(over: Record<string, unknown> = {}, d = data([pub()], [art()])) {
  const api = { listAttention: vi.fn().mockResolvedValue(d), ...over };
  render(
    <ApiProvider api={api as unknown as Api}>
      <Attention />
    </ApiProvider>,
  );
  return api;
}

beforeEach(() => {
  role = "super_admin";
});

describe("экран «Ждет решения»", () => {
  it("рисует публикацию и статью словами, ссылки только https с noopener", async () => {
    show();
    expect(await screen.findByText("Как выбрать столешницу")).toBeTruthy();
    expect(screen.getByText("Неясно, вышла ли")).toBeTruthy();
    expect(screen.getByText("Просит правки")).toBeTruthy();
    const a = screen.getByRole("link", { name: "Открыть сайт" });
    expect(a.getAttribute("rel")).toBe("noopener noreferrer");
    expect(a.getAttribute("target")).toBe("_blank");
  });

  it("пусто: «Решений не ждет ничего»", async () => {
    show({}, data([]));
    expect(await screen.findByText("Решений не ждет ничего.")).toBeTruthy();
  });

  it("«Вышла» отправляет адрес и перечитывает список", async () => {
    const decidePublication = vi.fn().mockResolvedValue({ status: "published" });
    const api = show({ decidePublication });
    await userEvent.click(await screen.findByRole("button", { name: "Вышла" }));
    const input = screen.getByLabelText(/Адрес вышедшей статьи/);
    await userEvent.clear(input);
    await userEvent.type(input, "https://kitchens.example/stoleshnitsa");
    await userEvent.click(screen.getByRole("button", { name: "Отметить вышедшей" }));
    await waitFor(() => expect(decidePublication).toHaveBeenCalledWith("c1", "p1", "published", "https://kitchens.example/stoleshnitsa", undefined));
    await waitFor(() => expect(api.listAttention).toHaveBeenCalledTimes(2));
  });

  it("адрес не https блокирует отправку", async () => {
    const decidePublication = vi.fn();
    show({ decidePublication });
    await userEvent.click(await screen.findByRole("button", { name: "Вышла" }));
    const input = screen.getByLabelText(/Адрес вышедшей статьи/);
    await userEvent.clear(input);
    await userEvent.type(input, "http://x.example");
    expect((screen.getByRole("button", { name: "Отметить вышедшей" }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.clear(input);
    expect((screen.getByRole("button", { name: "Отметить вышедшей" }) as HTMLButtonElement).disabled).toBe(true);
    expect(decidePublication).not.toHaveBeenCalled();
  });

  it("«Не вышла» без подтверждения запрос не шлет, с подтверждением шлет confirmed=true", async () => {
    const decidePublication = vi.fn().mockResolvedValue({ status: "queued" });
    show({ decidePublication });
    await userEvent.click(await screen.findByRole("button", { name: "Не вышла" }));
    const go = screen.getByRole("button", { name: "Подтвердить: не вышла" }) as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    await userEvent.click(go);
    expect(decidePublication).not.toHaveBeenCalled();
    await userEvent.click(screen.getByLabelText(/Я проверил площадку: статьи там нет/));
    await userEvent.click(go);
    await waitFor(() => expect(decidePublication).toHaveBeenCalledWith("c1", "p1", "not_published", undefined, true));
  });

  it("«Не выйдет» и обычный повтор уходят сразу", async () => {
    const decidePublication = vi.fn().mockResolvedValue({ status: "failed" });
    const retryPublication = vi.fn().mockResolvedValue({ status: "queued" });
    show({ decidePublication, retryPublication });
    await userEvent.click(await screen.findByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(retryPublication).toHaveBeenCalledWith("c1", "p1", undefined));
    await userEvent.click(screen.getByRole("button", { name: "Не выйдет" }));
    await waitFor(() => expect(decidePublication).toHaveBeenCalledWith("c1", "p1", "failed", undefined, undefined));
  });

  it("retry_confirmed требует подтверждения", async () => {
    const retryPublication = vi.fn().mockResolvedValue({ status: "queued" });
    show({ retryPublication }, data([pub({ actions: ["retry_confirmed"] })]));
    await userEvent.click(await screen.findByRole("button", { name: "Повторить" }));
    const go = screen.getByRole("button", { name: "Подтвердить повтор" });
    await userEvent.click(go);
    expect(retryPublication).not.toHaveBeenCalled();
    await userEvent.click(screen.getByLabelText(/Прошлая попытка могла выйти/));
    await userEvent.click(go);
    await waitFor(() => expect(retryPublication).toHaveBeenCalledWith("c1", "p1", true));
  });

  it("reauth_required показывает плашку ввода кода", async () => {
    const decidePublication = vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403));
    show({ decidePublication, totpVerify: vi.fn() });
    await userEvent.click(await screen.findByRole("button", { name: "Не выйдет" }));
    expect(await screen.findByText(REAUTH_TEXT)).toBeTruthy();
  });

  it("код ошибки показывается словами", async () => {
    const decidePublication = vi.fn().mockRejectedValue(new ApiRequestError("not_waiting", 409));
    show({ decidePublication });
    await userEvent.click(await screen.findByRole("button", { name: "Не выйдет" }));
    expect(await screen.findByText(/уже решили/)).toBeTruthy();
  });

  it("комментарий с ПДн помечен, без ПДн пометки нет", async () => {
    show({}, data([], [art({ comment_pii: ["phone"] }), art({ id: "a10", slug: "x", title: "Другая" })]));
    expect(await screen.findAllByText(/автору он не выгрузится/)).toHaveLength(1);
  });

  it("кнопка выгрузки правок только у суперадмина", async () => {
    const save = vi.spyOn(ledger, "saveBlob").mockImplementation(() => {});
    const downloadRevisions = vi.fn().mockResolvedValue(new Blob(["x"]));
    show({ downloadRevisions });
    await userEvent.click(await screen.findByRole("button", { name: "Скачать правки для автора" }));
    await waitFor(() => expect(downloadRevisions).toHaveBeenCalledWith("c1"));
    expect(save).toHaveBeenCalled();
  });

  it("у админа кнопки выгрузки нет", async () => {
    role = "admin";
    show();
    await screen.findByText("Цены на фасады");
    expect(screen.queryByRole("button", { name: "Скачать правки для автора" })).toBeNull();
  });
});

describe("нормализация ответа", () => {
  it("отбрасывает неизвестные статусы, каналы и действия", () => {
    const r = normalizeAdminAttention({
      publications: [{ ...pub(), actions: ["published", "hack"] }, { ...pub({ id: "p2" }), status: "weird" }, { ...pub({ id: "p3" }), channel: "fax" }, "x"],
      articles: [art(), { ...art({ id: "a2" }), status: "approved" }],
      counts: { failed: 2 },
    });
    expect(r.publications).toHaveLength(1);
    expect(r.publications[0].actions).toEqual(["published"]);
    expect(r.articles).toHaveLength(1);
    expect(r.counts.failed).toBe(2);
    expect(r.counts.unknown).toBe(0);
  });
});
