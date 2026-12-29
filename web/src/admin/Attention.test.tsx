import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link, MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { normalizeAdminAttention } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type AdminAttention, type AdminAttentionArticle, type AdminAttentionFormat, type AdminAttentionPublication, type AdminBlogFile, type AdminOldPrices, type Api } from "../api/types";
import * as ledger from "./ledgerModel";
import Attention from "./Attention";
import { REAUTH_TEXT } from "./totpModel";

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
const file = (over: Partial<AdminBlogFile> = {}): AdminBlogFile => ({
  id: "f1", client_id: "c1", client_name: "Echo AI", client_slug: "c-bbb", repo: "owner/blog", path: "blog/novaya.md", kind: "new", base_sha: "", blob_sha: "c".repeat(40),
  first_seen_at: "2026-12-15T10:00:00Z", last_seen_at: "2026-12-15T10:15:00Z", history_url: "https://github.com/owner/blog/commits/main/blog/novaya.md", ...over,
});
const data = (publications: AdminAttentionPublication[], articles: AdminAttentionArticle[] = [], files: AdminBlogFile[] = [], formats: AdminAttentionFormat[] = []): AdminAttention => ({
  publications, articles, files, formats, limit: 200, counts: { unknown: 0, unknown_needs_human: 0, failed: 0, awaiting_needs_human: 0, revision_requested: 0, rejected: 0, blog_files: files.length, formats: formats.length },
});

function show(over: Record<string, unknown> = {}, d = data([pub()], [art()]), path = "/admin/clients") {
  const api = { listAttention: vi.fn().mockResolvedValue(d), ...over };
  render(
    <MemoryRouter initialEntries={[path]}>
    <ApiProvider api={api as unknown as Api}>
      <Attention />
    </ApiProvider>
    </MemoryRouter>,
  );
  return api;
}

beforeEach(() => {
  role = "super_admin";
});

describe("формат статей ждет команду (Issue #1020)", () => {
  const ask = (over: Partial<AdminAttentionFormat> = {}): AdminAttentionFormat => ({ client_id: "c7", client_name: "Мебель", site_url: "https://mebel.example", reasons: ["no_deploy_workflow"], has_format: true, since: "2026-12-28T09:00:00Z", ...over });
  it("причина словами и кнопка ведет в карточку клиента, прямо к формату", async () => {
    show({}, data([], [], [], [ask(), ask({ client_id: "c8", reasons: ["format_unfit"], has_format: false }), ask({ client_id: "c9", reasons: ["что-то новое", "unfilled_keys"] })]), "/admin/clients#decisions");
    expect(await screen.findByText("Не нашли сборку сайта после слияния в основную ветку.")).toBeTruthy();
    expect(screen.getByText(/не подходит к адресу сайта/)).toBeTruthy();
    expect(screen.getByText("В статьях есть поля, которые мы не заполняем; нужна ручная проверка.")).toBeTruthy();
    expect(screen.getAllByRole("link", { name: "Проверить формат" })[0].getAttribute("href")).toBe("/admin/clients/c7/format");
    expect(screen.getByRole("link", { name: "Вписать формат" }).getAttribute("href")).toBe("/admin/clients/c8/format");
  });
  it("ответ сервера: строка без клиента не теряется молча, старый ответ без списка не «решений нет»", () => {
    const counts = { unknown: 0, unknown_needs_human: 0, failed: 0, awaiting_needs_human: 0, revision_requested: 0, rejected: 0, blog_files: 0, formats: 2 };
    const raw = { publications: [], articles: [], files: [], exhausted: [], limit: 200, counts };
    const ok = normalizeAdminAttention({ ...raw, formats: [ask()] });
    expect(ok.formats).toEqual([ask()]);
    expect(ok.counts_incomplete).toBeUndefined();
    expect(normalizeAdminAttention({ ...raw, formats: [ask(), { client_name: "без номера" }] }).counts_incomplete).toBe(true);
    expect(normalizeAdminAttention({ ...raw, counts: { ...counts, formats: undefined } }).counts_incomplete).toBe(true);
  });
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

  it("пусто: раздела на экране нет", async () => {
    const api = show({}, data([]));
    await waitFor(() => expect(api.listAttention).toHaveBeenCalled());
    await waitFor(() => expect(document.body.textContent).toBe(""));
  });

  it("пришли по ссылке из оповещения, а решений уже нет: одна строка об этом", async () => {
    show({}, data([]), "/admin/clients#decisions");
    expect((await screen.findByRole("status")).textContent).toBe("Решать сейчас нечего.");
  });

  it("сбой по ссылке #decisions: после «Повторить» раздел открыт, без ссылки свернут", async () => {
    for (const path of ["/admin/clients#decisions", "/admin/clients"]) {
      show({ listAttention: vi.fn().mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue(data([pub()])) }, undefined, path);
      await userEvent.click(await screen.findByRole("button", { name: "Повторить" }));
      const box = (await screen.findByRole("heading", { name: "Ждет решения" })).closest("details")!;
      expect(box.open).toBe(path.includes("#"));
      cleanup();
    }
  });

  it("пока решение отправляется, второй раз оно не нажимается", async () => {
    let finish!: (v: unknown) => void;
    const decidePublication = vi.fn().mockReturnValue(new Promise((r) => { finish = r; }));
    const api = show({ decidePublication });
    await userEvent.click(await screen.findByRole("button", { name: "Не выйдет" }));
    for (const name of ["Вышла", "Не вышла", "Не выйдет", "Повторить"]) expect((screen.getByRole("button", { name }) as HTMLButtonElement).disabled).toBe(true);
    expect(api.listAttention).toHaveBeenCalledTimes(1); // список еще не перечитывали: держит именно отправка
    finish({ status: "failed" });
    await waitFor(() => expect(api.listAttention).toHaveBeenCalledTimes(2));
  });

  it("свернут, в заголовке число; по ссылке #decisions открыт сразу", async () => {
    show();
    const box = (await screen.findByRole("heading", { name: "Ждет решения" })).closest("details")!;
    expect(box.open).toBe(false);
    expect(box.querySelector("summary")?.textContent).toBe("Ждет решения2");
    cleanup();
    show({}, undefined, "/admin/clients#decisions");
    await waitFor(() => expect(screen.getByRole("heading", { name: "Ждет решения" }).closest("details")!.open).toBe(true));
  });

  it("список обрезан пределом сервера: «не менее», а не точное число", async () => {
    show({}, { ...data([pub()], [art()]), limit: 1 });
    expect(await screen.findByText("не менее 2")).toBeTruthy();
  });

  it("повторное нажатие той же ссылки открывает свернутый раздел снова", async () => {
    const api = { listAttention: vi.fn().mockResolvedValue(data([pub()])) };
    render(
      <MemoryRouter initialEntries={["/admin/clients"]}>
        <ApiProvider api={api as unknown as Api}><Link to="/admin/clients#decisions">Разобрать</Link><Attention /></ApiProvider>
      </MemoryRouter>,
    );
    const box = (await screen.findByRole("heading", { name: "Ждет решения" })).closest("details")!;
    for (let i = 0; i < 2; i++) {
      await userEvent.click(screen.getByRole("link", { name: "Разобрать" }));
      await waitFor(() => expect(box.open).toBe(true));
      await userEvent.click(box.querySelector("summary")!);
      await waitFor(() => expect(box.open).toBe(false));
    }
  });

  it("строки, которых кабинет не понял: предупреждение, а не «решений нет»", async () => {
    show({}, normalizeAdminAttention({ ...data([]), exhausted: [], publications: [{ ...pub(), channel: "fax" }] }));
    expect(await screen.findByText(/прочитано не полностью/)).toBeTruthy();
    cleanup();
    show({}, normalizeAdminAttention({ ...data([]), exhausted: [], publications: null }));
    expect(await screen.findByText(/прочитано не полностью/)).toBeTruthy();
    cleanup();
    const full = normalizeAdminAttention({ ...data([pub()]), exhausted: [] });
    expect(full.counts_incomplete).toBeUndefined();
  });

  it("сбой загрузки виден, «Повторить» читает список заново", async () => {
    const listAttention = vi.fn().mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue(data([pub()]));
    show({ listAttention });
    await userEvent.click(await screen.findByRole("button", { name: "Повторить" }));
    expect(await screen.findByText("Как выбрать столешницу")).toBeTruthy();
  });

  it("пока список перечитывается после решения, раздел остается открытым", async () => {
    let finish!: (d: AdminAttention) => void;
    const listAttention = vi.fn().mockResolvedValueOnce(data([pub()], [art()])).mockReturnValue(new Promise((r) => { finish = r; }));
    show({ listAttention, decidePublication: vi.fn().mockResolvedValue({ status: "published" }) }, undefined, "/admin/clients#decisions");
    await userEvent.click(await screen.findByRole("button", { name: "Вышла" }));
    const input = screen.getByLabelText(/Адрес вышедшей статьи/);
    await userEvent.clear(input);
    await userEvent.type(input, "https://kitchens.example/stoleshnitsa");
    await userEvent.click(screen.getByRole("button", { name: "Отметить вышедшей" }));
    await waitFor(() => expect(listAttention).toHaveBeenCalledTimes(2));
    const box = () => screen.getByRole("heading", { name: "Ждет решения" }).closest("details")!;
    expect(box().open).toBe(true);
    // решенная строка еще видна, но второй раз не нажимается
    expect((screen.getByRole("button", { name: "Вышла" }) as HTMLButtonElement).disabled).toBe(true);
    finish(data([], [art()]));
    await waitFor(() => expect(screen.queryByText("Как выбрать столешницу")).toBeNull());
    expect(box().open).toBe(true);
  });

  it("показывает очередь сверх остатка без действий над публикацией и согласованием", async () => {
    const row = { client_id: "c1", client_name: "Проект", slug: "article-1", title: "Согласованная статья" };
    const response = normalizeAdminAttention({ ...data([]), exhausted: [row, null, { slug: "broken" }] });
    expect(response.exhausted).toEqual([row]);
    expect(response.counts_incomplete).toBe(true);
    show({}, response);
    const section = await screen.findByRole("region", { name: "Остаток выпущен" });
    expect(section.textContent).toContain("Согласованная статья");
    expect(section.querySelector("button")).toBeNull();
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

describe("файлы блога (решение 895, часть 5в)", () => {
  it("рисует путь, вид и ссылку на историю; выпуск только после отметки о прочтении", async () => {
    const decideBlogFile = vi.fn().mockResolvedValue({ status: "approved" });
    const api = show({ decideBlogFile }, data([], [], [file(), file({ id: "f2", path: "blog/staraya.md", kind: "delete", base_sha: "d".repeat(40), blob_sha: "", history_url: "javascript:alert(1)" })]));
    expect(await screen.findByText("blog/novaya.md, owner/blog")).toBeTruthy();
    expect(screen.getByText("Новая статья")).toBeTruthy();
    expect(screen.getByText("Удаление")).toBeTruthy();
    expect(screen.getByText(/статья пропадет с сайта/)).toBeTruthy();
    // ссылка только https: у второго файла ссылки нет, вместо нее подсказка
    const links = screen.getAllByRole("link", { name: "Прочитать текст" });
    expect(links).toHaveLength(1);
    expect(screen.getByText(/Ссылки на текст нет/)).toBeTruthy();
    expect(links[0].getAttribute("href")).toBe("https://github.com/owner/blog/blob/main/blog/novaya.md"); // сразу текст, а не список правок
    expect(links[0].getAttribute("rel")).toBe("noopener noreferrer");
    await userEvent.click(screen.getAllByRole("button", { name: "Выпустить" })[0]);
    const go = screen.getByRole("button", { name: "Подтвердить: выпустить" });
    expect((go as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.click(go);
    await waitFor(() => expect(decideBlogFile).toHaveBeenCalledWith("f1", "approve", true));
    await waitFor(() => expect(api.listAttention).toHaveBeenCalledTimes(2));
  });

  it("у удаления отметка про намеренное удаление, а не про прочтение текста", async () => {
    show({ decideBlogFile: vi.fn() }, data([], [], [file({ kind: "delete", base_sha: "d".repeat(40), blob_sha: "" })]));
    await userEvent.click(await screen.findByRole("button", { name: "Выпустить" }));
    expect(screen.getByText(/Статью удалили намеренно/)).toBeTruthy();
    expect(screen.queryByText(/Текст прочитан/)).toBeNull();
    expect(screen.getByRole("link", { name: "Посмотреть, что удалили" }).getAttribute("href")).toContain("/commits/main/"); // самого файла уже нет
  });

  it("«Не выпускать» спрашивает подтверждение и шлет reject без подтверждения прочтения", async () => {
    const decideBlogFile = vi.fn().mockResolvedValue({ status: "rejected" });
    show({ decideBlogFile }, data([], [], [file()]));
    await userEvent.click(await screen.findByRole("button", { name: "Не выпускать" }));
    expect(screen.getByText(/спрашивать больше не будем/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить: не выпускать" }));
    await waitFor(() => expect(decideBlogFile).toHaveBeenCalledWith("f1", "reject", undefined));
  });

  it("ошибка сервера словами про файл", async () => {
    const decideBlogFile = vi.fn().mockRejectedValue(new ApiRequestError("not_waiting", 409));
    show({ decideBlogFile }, data([], [], [file()]));
    await userEvent.click(await screen.findByRole("button", { name: "Не выпускать" }));
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить: не выпускать" }));
    expect(await screen.findByText("По файлу уже решили: обновите список.")).toBeTruthy();
  });
});

describe("прежние цены на сайте (Issue #388)", () => {
  const old = (over: Partial<AdminOldPrices> = {}): AdminOldPrices => ({
    id: "op1", client_id: "c1", client_name: "Кухни на заказ", site_url: "https://kitchens.example", title: "Сколько стоит кухня", url: "https://kitchens.example/skolko/", since: "2026-12-15T10:00:00Z",
    places: ["Кухня стоит от 150 000 рублей."], brief_prices: ["Кухня от 170 000 руб."], prices: "e".repeat(64), ...over,
  });
  const withOld = (...rows: AdminOldPrices[]) => ({ ...data([]), old_prices: rows });

  it("показывает место в тексте и цены брифа; «верны» только с галочкой и с тем отпечатком, который видели", async () => {
    const confirmPrices = vi.fn().mockResolvedValue(undefined);
    const listAttention = vi.fn().mockResolvedValueOnce(withOld(old())).mockResolvedValue(withOld());
    show({ listAttention, confirmPrices });
    expect(await screen.findByText("Кухня стоит от 150 000 рублей.")).toBeTruthy();
    expect(screen.getByText("Кухня от 170 000 руб.")).toBeTruthy();
    expect(screen.getByRole("link", { name: /Открыть страницу/ }).getAttribute("href")).toBe("https://kitchens.example/skolko/");
    await userEvent.click(screen.getByRole("button", { name: "Цены верны" }));
    const yes = screen.getByRole("button", { name: "Подтвердить" }) as HTMLButtonElement;
    expect(yes.disabled).toBe(true);
    await userEvent.click(screen.getByLabelText("Я открыл страницу: цены на ней верны"));
    await userEvent.click(yes);
    expect(confirmPrices).toHaveBeenCalledWith("c1", "op1", "e".repeat(64));
    await waitFor(() => expect(screen.queryByText("Сколько стоит кухня")).toBeNull());
  });

  it("пустые списки названы словами, недавняя смена цен: понятный отказ", async () => {
    show({ confirmPrices: vi.fn().mockRejectedValue(new ApiRequestError("prices_changed", 409)) }, withOld(old({ places: [], brief_prices: [], prices: "" })));
    expect(await screen.findByText(/Место не нашли/)).toBeTruthy();
    expect(screen.getByText("Цен в брифе больше нет.")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Цены верны" }));
    await userEvent.click(screen.getByLabelText("Я открыл страницу: цены на ней верны"));
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
    expect(await screen.findByText(/Цены в брифе снова сменились/)).toBeTruthy();
  });

  it("ответ сервера: строка без отпечатка не теряется молча", () => {
    const counts = { unknown: 0, unknown_needs_human: 0, failed: 0, awaiting_needs_human: 0, revision_requested: 0, rejected: 0, blog_files: 0, formats: 0 };
    const raw = { publications: [], articles: [], files: [], formats: [], exhausted: [], limit: 200, counts };
    const ok = normalizeAdminAttention({ ...raw, old_prices: [old({ prices: "" })] });
    expect(ok.old_prices).toEqual([old({ prices: "" })]);
    expect(ok.counts_incomplete).toBeUndefined();
    const { prices: _, ...broken } = old();
    expect(normalizeAdminAttention({ ...raw, old_prices: [broken] }).counts_incomplete).toBe(true);
    expect(normalizeAdminAttention(raw).old_prices).toEqual([]);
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
    expect(r.files).toEqual([]);
    expect(r.counts.blog_files).toBe(0);
  });

  it("файлы блога: неизвестный вид и строки без номера отбрасываются", () => {
    const r = normalizeAdminAttention({
      files: [file(), { ...file({ id: "f2" }), kind: "rename" }, { ...file(), id: "" }, 7],
      counts: { blog_files: 3 },
    });
    expect(r.files.map((f) => f.id)).toEqual(["f1"]);
    expect(r.counts.blog_files).toBe(3);
  });
});
