import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeSiteEdit } from "../api/client";
import { ApiRequestError, type Api, type Me, type SiteEditItem, type SiteEditState } from "../api/types";
import { SessionProvider } from "../auth/session";
import SiteEdit from "./SiteEdit";
import { editErrorText, editReason } from "./siteEditModel";

const edit = (over: Partial<SiteEditItem> = {}): SiteEditItem => ({
  id: "e1",
  publication_id: "p1",
  old: false,
  auto: false,
  link: null,
  retire: null,
  post_url: "https://shop.ru/kak-vybrat/",
  field: "title",
  before: "Кухни",
  after: "Как выбрать кухню: таблица размеров",
  basis: "manual",
  status: "proposed",
  status_text: "Ждет вашего согласия",
  error: null,
  before_sha: "a".repeat(64),
  created_at: "2026-12-15T10:00:00Z",
  expires_at: "2026-12-18T10:00:00Z",
  verified_at: null,
  can_approve: true,
  can_reject: true,
  can_rollback: false,
  can_check: false,
  ...over,
});
const state = (over: Partial<SiteEditState> = {}): SiteEditState => ({
  available: true,
  reason: null,
  enabled: true,
  site_url: "https://xn--e1afmkfd.xn--p1ai",
  note: "Безопасная правка меняет только заголовок и краткое описание.",
  limits: { per_day: 5, used_today: 1, title_max: 200, excerpt_max: 500 },
  posts: [{ publication_id: "p1", post_id: 10, url: "https://shop.ru/kak-vybrat/", article_title: "Как выбрать кухню" }],
  edits: [],
  journal: [],
  old: { open: false, enabled: false, allowed: false, auto: false, text: false, retire: "permission_off", current: false },
  ...over,
});
const me = (role: "owner" | "member"): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "Магазин", slug: "m" },
  platform_role: "client",
  membership_role: role,
  admin_sections: [],
  connections: [],
  site: null,
});

function show(over: Record<string, unknown> = {}, role: "owner" | "member" = "owner") {
  const api = { me: vi.fn().mockResolvedValue(me(role)), getSiteEdit: vi.fn().mockResolvedValue(state()), ...over };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <SiteEdit />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}

describe("Безопасная правка", () => {
  it("старую запись правит сотрудник: владелец видит ее отдельно и может вернуть прежнее", async () => {
    const rollbackSiteEdit = vi.fn().mockResolvedValue({});
    const old = edit({ old: true, publication_id: "", status: "verified", can_approve: false, can_reject: false, can_rollback: true });
    show({ getSiteEdit: vi.fn().mockResolvedValue(state({ enabled: false, edits: [old], old: { open: true, enabled: true, allowed: true, auto: true, text: true, retire: null, current: true } })), rollbackSiteEdit });
    expect(await screen.findByText("Заголовок записи, старая запись сайта")).toBeTruthy();
    expect(screen.getByText(/Старые записи сайта правит сотрудник Echo AI/)).toBeTruthy();
    // правки без согласия на каждую разрешены отдельно: обещать обратное нельзя
    expect(screen.getByText(/заголовки слабых записей, старых и наших, меняем сами/)).toBeTruthy();
    expect(screen.getByText(/Исключение: заголовки слабых записей мы меняем сами/)).toBeTruthy();
    expect(document.body.textContent).not.toContain("Ничего не пишется на сайт без него");
    await userEvent.click(screen.getByRole("button", { name: "Откатить" }));
    expect(rollbackSiteEdit).toHaveBeenCalledWith("e1");
  });

  it("выключена: включить можно только после подтверждения условий", async () => {
    const setSiteEditEnabled = vi.fn().mockResolvedValue(state({ enabled: true }));
    const api = show({ getSiteEdit: vi.fn().mockResolvedValue(state({ enabled: false })), setSiteEditEnabled });
    const btn = (await screen.findByRole("button", { name: "Включить безопасную правку" })) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    expect(screen.queryByText("Новая правка")).toBeNull();
    expect(screen.getByText(/менять на сайте пример\.рф заголовок/)).toBeTruthy();
    await userEvent.click(screen.getByRole("checkbox"));
    expect(btn.disabled).toBe(false);
    await userEvent.click(btn);
    expect(setSiteEditEnabled).toHaveBeenCalledWith(true, "https://xn--e1afmkfd.xn--p1ai");
    expect(api.getSiteEdit).toHaveBeenCalledTimes(2);
  });

  it("сайт сменился после открытия вкладки: отказ объяснен, назван новый сайт, согласие спрошено заново", async () => {
    const getSiteEdit = vi.fn().mockResolvedValueOnce(state({ enabled: false })).mockResolvedValue(state({ enabled: false, site_url: "https://novyi.ru" }));
    show({ getSiteEdit, setSiteEditEnabled: vi.fn().mockRejectedValue(new ApiRequestError("site_changed", 409)) });
    await userEvent.click(await screen.findByRole("checkbox"));
    await userEvent.click(screen.getByRole("button", { name: "Включить безопасную правку" }));
    expect(await screen.findByText(/Адрес сайта с тех пор изменился, правку мы не включили/)).toBeTruthy();
    expect(await screen.findByText(/менять на сайте novyi\.ru/)).toBeTruthy();
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(false);
    expect((screen.getByRole("button", { name: "Включить безопасную правку" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("нажатие тратит согласие: после любого отказа галочку ставят заново", async () => {
    show({ getSiteEdit: vi.fn().mockResolvedValue(state({ enabled: false })), setSiteEditEnabled: vi.fn().mockRejectedValue(new ApiRequestError("no_access", 409)) });
    await userEvent.click(await screen.findByRole("checkbox"));
    await userEvent.click(screen.getByRole("button", { name: "Включить безопасную правку" }));
    await waitFor(() => expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(false));
  });

  it("экран сам обновился, а сайт уже другой: согласие, данное прежнему, не переходит", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const old = state({ enabled: false, edits: [edit({ status: "applying" })] });
      show({ getSiteEdit: vi.fn().mockResolvedValueOnce(old).mockResolvedValue({ ...old, site_url: "https://novyi.ru" }) });
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      await user.click(await screen.findByRole("checkbox"));
      expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(true);
      await vi.advanceTimersByTimeAsync(5_000);
      expect(await screen.findByText(/менять на сайте novyi\.ru/)).toBeTruthy();
      expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("нет доступа к WordPress: причина словами и ссылка на подключения, кнопок правки нет", async () => {
    show({ getSiteEdit: vi.fn().mockResolvedValue(state({ available: false, reason: "no_access", enabled: false })) });
    expect(await screen.findByText("Безопасная правка пока недоступна")).toBeTruthy();
    expect(screen.getByText(/Подключите доступ к WordPress с ролью «Автор»/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Включить/ })).toBeNull();
  });

  it("предпросмотр: поле, запись и значение уходят на сервер; сайт при этом не меняется", async () => {
    const proposeSiteEdit = vi.fn().mockResolvedValue(edit());
    const getSiteEdit = vi.fn().mockResolvedValueOnce(state()).mockResolvedValue(state({ edits: [edit()] }));
    show({ getSiteEdit, proposeSiteEdit });
    await screen.findByText("Новая правка");
    await userEvent.type(screen.getByRole("textbox"), "Как выбрать кухню: таблица размеров");
    await userEvent.click(screen.getByRole("button", { name: "Показать предпросмотр" }));
    expect(proposeSiteEdit).toHaveBeenCalledWith({ publication_id: "p1", field: "title", value: "Как выбрать кухню: таблица размеров" });
    const card = await screen.findByText("Было");
    expect(card).toBeTruthy();
    expect(screen.getByTestId("edit-before").textContent).toBe("Кухни");
    expect(screen.getByTestId("edit-after").textContent).toBe("Как выбрать кухню: таблица размеров");
  });

  it("согласие уходит вместе с меткой предпросмотра", async () => {
    const approveSiteEdit = vi.fn().mockResolvedValue(edit({ status: "verified" }));
    show({ getSiteEdit: vi.fn().mockResolvedValue(state({ edits: [edit()] })), approveSiteEdit });
    await userEvent.click(await screen.findByRole("button", { name: "Согласовать и записать на сайт" }));
    expect(approveSiteEdit).toHaveBeenCalledWith("e1", "a".repeat(64));
  });

  it("предпросмотр устарел: понятный текст ошибки, список перечитывается", async () => {
    const approveSiteEdit = vi.fn().mockRejectedValue(new ApiRequestError("preview_changed", 409));
    const api = show({ getSiteEdit: vi.fn().mockResolvedValue(state({ edits: [edit()] })), approveSiteEdit });
    await userEvent.click(await screen.findByRole("button", { name: "Согласовать и записать на сайт" }));
    expect(await screen.findByText("Предпросмотр устарел. Сделайте новое предложение.")).toBeTruthy();
    await waitFor(() => expect(api.getSiteEdit).toHaveBeenCalledTimes(2));
  });

  it("выполненная правка проверена и откатывается; неизвестный исход предлагает проверку", async () => {
    const rollbackSiteEdit = vi.fn().mockResolvedValue(edit({ status: "rolled_back" }));
    const checkSiteEdit = vi.fn().mockResolvedValue(edit());
    const edits = [
      edit({ id: "v", status: "verified", can_approve: false, can_reject: false, can_rollback: true }),
      edit({ id: "u", status: "unknown", error: "interrupted", can_approve: false, can_reject: false, can_check: true }),
    ];
    show({ getSiteEdit: vi.fn().mockResolvedValue(state({ edits })), rollbackSiteEdit, checkSiteEdit });
    const v = (await screen.findByText("Выполнено и проверено")).closest("li") as HTMLElement;
    await userEvent.click(within(v).getByRole("button", { name: "Откатить" }));
    expect(rollbackSiteEdit).toHaveBeenCalledWith("v");
    const u = screen.getByText("Исход неизвестен: нужна проверка").closest("li") as HTMLElement;
    expect(within(u).getByTestId("edit-reason").textContent).toContain("Нажмите «Проверить»");
    await userEvent.click(within(u).getByRole("button", { name: "Проверить" }));
    expect(checkSiteEdit).toHaveBeenCalledWith("u");
  });

  it("участник без роли владельца видит состояние, но не кнопки", async () => {
    show({ getSiteEdit: vi.fn().mockResolvedValue(state({ edits: [edit()] })) }, "member");
    expect(await screen.findByText("Было")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Согласовать|Отклонить|Откатить|Проверить|Выключить|Показать/ })).toBeNull();
    expect(screen.getByText(/Включает и согласует правки только владелец клиента/)).toBeTruthy();
  });

  it("правка отключена после предложения: согласовать нельзя, сказано почему", async () => {
    show({ getSiteEdit: vi.fn().mockResolvedValue(state({ enabled: false, edits: [edit()] })) });
    const btn = (await screen.findByRole("button", { name: "Согласовать и записать на сайт" })) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    expect(screen.getByText(/Безопасная правка выключена: включите ее, чтобы согласовать/)).toBeTruthy();
  });

  it("не обещает позиций, трафика и попадания в ответы нейросетей", async () => {
    show({ getSiteEdit: vi.fn().mockResolvedValue(state({ edits: [edit({ status: "verified", can_rollback: true })] })) });
    await screen.findByText("Правки");
    const text = (document.body.textContent ?? "").toLowerCase();
    for (const word of ["гарантир", "вырастет", "топ-", "первое место", "увеличит трафик"]) expect(text).not.toContain(word);
  });
});

describe("Разбор ответа и тексты", () => {
  it("мусор в ответе не включает кнопки и не ломает экран", () => {
    const s = normalizeSiteEdit({ available: "yes", edits: [{ id: 5, status: "weird", can_approve: "true" }, null, "x"], posts: [7], limits: null, journal: [[]] });
    expect(normalizeSiteEdit({ site_url: "https://shop.ru" }).site_url).toBe("https://shop.ru");
    expect(s.site_url).toBeNull();
    expect(s.available).toBe(false);
    expect(s.enabled).toBe(false);
    expect(s.edits).toHaveLength(1);
    expect(s.edits[0]).toMatchObject({ status: "unknown", can_approve: false, can_reject: false, can_rollback: false, can_check: false, id: "" });
    expect(s.limits).toEqual({ per_day: 0, used_today: 0, title_max: 0, excerpt_max: 0 });
  });

  it("коды ошибок: известные словами, чтение сайта с причиной, неизвестные общим текстом", () => {
    expect(editErrorText(new ApiRequestError("daily_limit", 429))).toContain("предел правок за сутки");
    expect(editErrorText(new ApiRequestError("restore_hold", 409))).toContain("восстанавливаем базу");
    expect(editErrorText(new ApiRequestError("site_error", 502, { reason: "auth" }))).toBe("Не удалось прочитать запись на сайте: сайт не принял пароль приложения. Ничего не изменено.");
    expect(editErrorText(new ApiRequestError("site_error", 502))).toBe("Не удалось прочитать запись на сайте. Ничего не изменено.");
    expect(editErrorText(new ApiRequestError("странный_код", 500))).not.toContain("странный_код");
  });

  it("причины состояния: известные словами, чтения и записи общим текстом, чужой код усечен", () => {
    expect(editReason({ status: "verified", error: null })).toBeNull();
    expect(editReason({ status: "failed", error: "mismatch" })).toContain("вернули прежнее значение");
    expect(editReason({ status: "failed", error: "restore_hold" })).toContain("восстанавливаем базу");
    expect(editReason({ status: "unknown", error: "reply_error" })).toContain("Сайт ответил ошибкой");
    expect(editReason({ status: "unknown", error: "too_early" })).toContain("через 3 минуты");
    expect(editReason({ status: "unknown", error: "rollback_early" })).toContain("возврат может дойти");
    expect(editErrorText(new ApiRequestError("target_protected", 409))).toContain("закрыта паролем");
    expect(editReason({ status: "failed", error: "mismatch", field: "link" })).toContain("убрали ссылку");
    expect(editReason({ status: "verified", error: "changed_since", field: "link" })).toContain("сначала верните ее");
    expect(editReason({ status: "unknown", error: "diverged", field: "link" })).toContain("Текст записи");
    expect(editReason({ status: "verified", error: "no_access", field: "link" })).toBe(editReason({ status: "verified", error: "no_access" }));
    expect(editReason({ status: "stale", error: "changed_on_site", field: "merge" })).toContain("мы ее не трогали");
    expect(editReason({ status: "failed", error: "target_noindex", field: "merge" })).toBe("Страница, куда поведет адрес, закрыта от поиска (noindex): поиск потерял бы обе. Возьмите другую. Ничего не записано.");
    expect(editReason({ status: "unknown", error: "live_wait", field: "trash" })).toContain("через 3 минуты");
    expect(editReason({ status: "failed", error: "write_forbidden" })).toContain("Сайт не ответил или отказал");
    expect(editReason({ status: "failed", error: "x".repeat(100) })?.length).toBeLessThan(70);
  });
});
