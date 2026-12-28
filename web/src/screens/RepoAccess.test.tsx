import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { demoPageEdit } from "../api/mockPageEdit";
import { ApiRequestError, type Api, type Me, type RepoAccess as Access, type RepoFormatProposal } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { PAGE_EDIT_LABEL, PAGE_EDIT_VERSION } from "../pageEdit";
import { AUTO_MERGE_LABEL, AUTO_MERGE_VERSION, CONSENT_LABEL, CONSENT_RISKS, CONSENT_VERSION, REMOTE_OK } from "../repoAccess";
import { RepoAccess } from "./RepoAccess";

// Доступ к репозиторию сайта в кабинете (решение 131, Issue #589, этап 3): токен не хранится на экране, согласие обязательно,
// состояния загрузка и ошибка не выдаются за «не подключено», отключение говорит, что остается у клиента.

const owner: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: { url: "https://a.ru", engine: "static", metrika_counter_id: null, webmaster_host_id: null },
};
const member: Me = { ...owner, membership_role: "member" };
const VERSION = CONSENT_VERSION;
const none: Access = { status: "none", reason: null, repo: null, token_mask: null, expires_at: null, checked_at: null, format: null, format_source: null, proposal: null, consent_version: VERSION, consent_current: true, auto_merge: false, auto_merge_outdated: false, auto_merge_version: AUTO_MERGE_VERSION, method: null, app_available: false, app_consent_version: "", app_page: null };
const noFormat: Access = { ...none, status: "no_format", repo: "acme/site", token_mask: "…A1A1", expires_at: "2099-06-01T00:00:00Z", checked_at: "2026-12-14T10:00:00Z" };
const active: Access = { ...noFormat, status: "active", format: { dir: "src/content/blog", url: "https://a.ru/blog/{slug}/" } };
const TOKEN = "github_pat_" + "A1".repeat(20);

function Ready({ hide = false }: { hide?: boolean }) {
  const { state } = useSession();
  return state.status === "ready" ? <RepoAccess hideWhenNone={hide} /> : null;
}
async function show(me: Me, over: Record<string, unknown> = {}, hide = false) {
  const api = { me: vi.fn().mockResolvedValue(me), getRepoAccess: vi.fn().mockResolvedValue(none), getPageEdit: vi.fn().mockRejectedValue(new Error("нет")), detectRepoFormat: vi.fn().mockResolvedValue(none), ...over };
  const view = render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready hide={hide} />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  if (!hide) await screen.findByRole("heading", { name: "Доступ к репозиторию сайта" });
  return { api, view };
}
const fill = async (token = TOKEN, repo = "acme/site") => {
  await userEvent.type(await screen.findByLabelText("Репозиторий сайта"), repo);
  await userEvent.type(screen.getByLabelText("Токен"), token);
};

describe("доступ к репозиторию сайта", () => {
  it("до подключения: шаги, риски и согласие, поле токена закрыто, кнопка заблокирована без согласия", async () => {
    await show(owner);
    const t = (await screen.findByLabelText("Токен")) as HTMLInputElement;
    expect(t.type).toBe("password");
    expect(t.autocomplete).toBe("off");
    for (const r of CONSENT_RISKS) expect(screen.getByText(r)).toBeTruthy();
    expect(screen.getByRole("link", { name: /Открыть страницу создания токена на GitHub/ }).getAttribute("href")).toBe("https://github.com/settings/personal-access-tokens/new");
    await fill();
    const save = screen.getByRole("button", { name: "Проверить и сохранить" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    await userEvent.click(screen.getByLabelText(CONSENT_LABEL));
    expect(save.disabled).toBe(false);
  });

  it("«Скопировать задание» не содержит токена, даже если он уже введен", async () => {
    await show(owner);
    await fill();
    const text = document.querySelector("[data-ai-task] pre")?.textContent ?? "";
    expect(text).toContain("Fine-grained");
    expect(text).not.toContain(TOKEN);
  });

  it("сохранение отправляет версию согласия, стирает поле токена и показывает маску без токена", async () => {
    const save = vi.fn().mockResolvedValue(noFormat);
    const { view } = await show(owner, { saveRepoAccess: save, detectRepoFormat: vi.fn().mockResolvedValue(noFormat) });
    await fill();
    await userEvent.click(screen.getByLabelText(CONSENT_LABEL));
    await userEvent.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    await screen.findByText("Ждет настройки формата");
    expect(save).toHaveBeenCalledWith({ repo: "acme/site", token: TOKEN, consent: true, consent_version: VERSION });
    expect(screen.queryByLabelText("Токен")).toBeNull();
    expect(screen.getByText("…A1A1")).toBeTruthy();
    expect(view.container.textContent).not.toContain(TOKEN);
    expect(screen.getByText(/Пока формат не подтвержден, статьи не выходят/)).toBeTruthy();
  });

  it("ошибка сохранения: понятный текст, поле токена пустое, репозиторий остается", async () => {
    const save = vi.fn().mockRejectedValue(new ApiRequestError("repo_not_found", 422));
    await show(owner, { saveRepoAccess: save });
    await fill();
    await userEvent.click(screen.getByLabelText(CONSENT_LABEL));
    await userEvent.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    expect(await screen.findByText(/не показывает этому токену такой репозиторий/)).toBeTruthy();
    expect((screen.getByLabelText("Токен") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Репозиторий сайта") as HTMLInputElement).value).toBe("acme/site");
    expect(screen.queryByText(TOKEN)).toBeNull();
  });

  it("страница со старым текстом: сервер ждет другую версию, сохранять нельзя, есть «Обновить страницу»", async () => {
    const save = vi.fn();
    await show(owner, { saveRepoAccess: save, getRepoAccess: vi.fn().mockResolvedValue({ ...none, consent_version: "2099-01-01" }) });
    expect(await screen.findByText(/Текст согласия обновился, а эта страница открыта со старым/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Обновить страницу" })).toBeTruthy();
    expect(screen.queryByLabelText("Токен")).toBeNull();
    expect(save).not.toHaveBeenCalled();
  });

  it("версия согласия берется из текста сборки, а не из ответа сервера", async () => {
    const save = vi.fn().mockResolvedValue(noFormat);
    // сервер отдал ту же версию, что в сборке: уходит версия сборки
    await show(owner, { saveRepoAccess: save });
    await fill();
    await userEvent.click(screen.getByLabelText(CONSENT_LABEL));
    await userEvent.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][0].consent_version).toBe(CONSENT_VERSION);
  });

  it("устаревший текст согласия (409): согласие снимается, форма заменена кнопкой «Обновить страницу»", async () => {
    const save = vi.fn().mockRejectedValue(new ApiRequestError("consent_outdated", 409));
    const { api } = await show(owner, { saveRepoAccess: save });
    await fill();
    await userEvent.click(screen.getByLabelText(CONSENT_LABEL));
    await userEvent.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    expect(await screen.findAllByText(/Текст согласия обновился/)).toHaveLength(1); // одна плашка, а не две похожие (#764, Н5)
    expect(await screen.findByRole("button", { name: "Обновить страницу" })).toBeTruthy();
    expect(screen.queryByLabelText(CONSENT_LABEL)).toBeNull();
    expect(screen.queryByLabelText("Токен")).toBeNull();
    expect(api.getRepoAccess).toHaveBeenCalledTimes(1); // повторное чтение не должно подменить версию под старым текстом
  });

  it("повторное нажатие во время проверки не отправляет запрос дважды", async () => {
    let done: (v: Access) => void = () => undefined;
    const save = vi.fn().mockReturnValue(new Promise<Access>((r) => (done = r)));
    await show(owner, { saveRepoAccess: save });
    await fill();
    await userEvent.click(screen.getByLabelText(CONSENT_LABEL));
    const btn = screen.getByRole("button", { name: "Проверить и сохранить" });
    await userEvent.click(btn);
    expect((await screen.findByRole("button", { name: "Проверяем…" }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Проверяем…" }));
    expect(save).toHaveBeenCalledTimes(1);
    done(noFormat);
    await screen.findByText("Ждет настройки формата");
  });

  it("загрузка и сбой ответа не выдаются за «не подключено»: формы нет, есть «Повторить»", async () => {
    const get = vi.fn().mockRejectedValueOnce(new ApiRequestError("unexpected", 500)).mockResolvedValue(active);
    await show(owner, { getRepoAccess: get });
    expect(screen.queryByText("Не подключено")).toBeNull();
    expect(screen.queryByLabelText("Токен")).toBeNull();
    await userEvent.click(await screen.findByRole("button", { name: "Повторить" }));
    await screen.findByText("Подключено");
  });

  it("подключено: владельца-клиента тут же просим разрешить правку страниц, участника и сотрудника нет", async () => {
    const over = () => ({ getRepoAccess: vi.fn().mockResolvedValue(active), getPageEdit: vi.fn(async () => demoPageEdit({ enabled: false, edits: [] })), setPageEditPermission: vi.fn(async () => demoPageEdit({ edits: [] })) });
    const { api, view } = await show(owner, over());
    await userEvent.click(await screen.findByText("Прочитать и разрешить"));
    await userEvent.click(screen.getByLabelText(PAGE_EDIT_LABEL));
    await userEvent.click(screen.getByRole("button", { name: "Разрешить правку страниц" }));
    expect(await screen.findByText(/Правка страниц разрешена/)).toBeTruthy();
    expect((api as unknown as Record<string, unknown>).setPageEditPermission).toHaveBeenCalledWith(true, { version: PAGE_EDIT_VERSION, repo: "example/site", site_url: "https://example.ru" });
    view.unmount();
    for (const who of [member, { ...owner, platform_role: "admin" as const }]) {
      const next = await show(who, over());
      await screen.findByText("acme/site");
      expect(next.api.getPageEdit).not.toHaveBeenCalled();
      next.view.unmount();
    }
  });

  it("подключено: репозиторий, маска, формат, срок; токена на экране нет", async () => {
    const { view } = await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(active) });
    await screen.findByText("Подключено");
    expect(screen.getByText("acme/site")).toBeTruthy();
    expect(screen.getByText(/папка src\/content\/blog, адрес https:\/\/a\.ru\/blog\/\{slug\}\//)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Проверить доступ" })).toBeTruthy();
    expect(view.container.textContent).not.toContain("github_pat_");
  });

  it("срок токена: закончился и скоро кончится показываются предупреждением, нет срока это «нет данных»", async () => {
    const soon = new Date(Date.now() + 5 * 86_400_000).toISOString();
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue({ ...active, expires_at: soon }) });
    expect(await screen.findByText(/осталось [0-9]+ дн\./)).toBeTruthy();
  });
  it("токен просрочен", async () => {
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue({ ...active, expires_at: "2020-01-01T00:00:00Z" }) });
    expect(await screen.findByText(/Срок токена закончился/)).toBeTruthy();
  });
  it("GitHub не сообщил срок", async () => {
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue({ ...active, expires_at: null }) });
    expect(await screen.findByText(/GitHub не сообщил срок токена/)).toBeTruthy();
  });

  it("нужно действие: причина простыми словами, кнопка «Заменить токен» открывает форму", async () => {
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue({ ...active, status: "needs_action", reason: "token_invalid" }) });
    expect(await screen.findByText(/GitHub не принимает этот токен/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Заменить токен" }));
    expect(await screen.findByLabelText("Токен")).toBeTruthy();
  });

  it("проверка: временный сбой GitHub не меняет статус и сказано об этом", async () => {
    const check = vi.fn().mockResolvedValue({ ...active, problem: "network" });
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(active), checkRepoAccess: check });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить доступ" }));
    expect(await screen.findByText(/GitHub не ответил\. Попробуйте позже\. Статус доступа не менялся/)).toBeTruthy();
    expect(screen.getByText("Подключено")).toBeTruthy();
  });

  it("проверка прошла: короткое подтверждение", async () => {
    const check = vi.fn().mockResolvedValue({ ...active, problem: null });
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(active), checkRepoAccess: check });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить доступ" }));
    expect(await screen.findByText("Проверили: доступ читается.")).toBeTruthy();
  });

  it("отключение: сначала предупреждение о том, что останется в репозитории, потом стирание", async () => {
    const disconnect = vi.fn().mockResolvedValue({ remote_revoked: true });
    const get = vi.fn().mockResolvedValueOnce(active).mockResolvedValue({ ...none, reason: "client" });
    await show(owner, { getRepoAccess: get, disconnectRepoAccess: disconnect });
    await userEvent.click(await screen.findByRole("button", { name: "Отключить" }));
    expect(screen.getByText(/останутся в вашем репозитории/)).toBeTruthy();
    expect(disconnect).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    expect(await screen.findByText(/GitHub принял запрос на отзыв/)).toBeTruthy();
    expect(await screen.findByText("Не подключено")).toBeTruthy();
  });

  it("отзыв в GitHub не подтвержден: просим удалить токен самому", async () => {
    const disconnect = vi.fn().mockResolvedValue({ remote_revoked: false });
    const get = vi.fn().mockResolvedValueOnce(active).mockResolvedValue(none);
    await show(owner, { getRepoAccess: get, disconnectRepoAccess: disconnect });
    await userEvent.click(await screen.findByRole("button", { name: "Отключить" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    expect(await screen.findByText(/GitHub не подтвердил отзыв: удалите токен/)).toBeTruthy();
  });

  it("участник без роли владельца: только статус, кнопок и формы нет", async () => {
    await show(member, { getRepoAccess: vi.fn().mockResolvedValue(active) });
    await screen.findByText("Подключено");
    expect(screen.queryByRole("button", { name: "Отключить" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Проверить доступ" })).toBeNull();
    expect(screen.queryByLabelText("Токен")).toBeNull();
    expect(screen.getByText(/меняет только владелец проекта/)).toBeTruthy();
  });

  it("участник и не подключено: формы нет", async () => {
    await show(member);
    await screen.findByText("Не подключено");
    expect(screen.queryByLabelText("Токен")).toBeNull();
  });

  it("сайт больше не из репозитория, а доступ остался: блок виден и его можно отключить; без доступа блока нет", async () => {
    const { view } = await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(none) }, true);
    await waitFor(() => expect(view.container.textContent).toBe(""));
    view.unmount();
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(active) }, true);
    expect(await screen.findByRole("button", { name: "Отключить" })).toBeTruthy();
  });

  it("после смены адреса сайта прежний доступ удален: причина видна и форма открыта", async () => {
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue({ ...none, reason: "site_changed" }) });
    expect(await screen.findByText(/Адрес сайта в кабинете изменился, старый доступ удален/)).toBeTruthy();
    expect(screen.getByLabelText("Токен")).toBeTruthy();
  });
});

describe("RepoAccess в шагах WordPress и блога (hideWhenNone)", () => {
  it("сбой чтения: у того, у кого репозитория не было, красной плашки нет", async () => {
    const getRepoAccess = vi.fn().mockRejectedValue(new ApiRequestError("unexpected", 500));
    const { view } = await show(owner, { getRepoAccess }, true);
    const container = view.container;
    await waitFor(() => expect(getRepoAccess).toHaveBeenCalled());
    expect(container.textContent).not.toMatch(/репозитор/i);
  });
});

describe("проверка при отказе записи", () => {
  it("репозиторий читается, но запись не подтверждена: так и сказано, а не просто «доступ читается»", async () => {
    const forbidden: Access = { ...none, status: "needs_action", reason: "forbidden", repo: "acme/site", token_mask: "…abcd" };
    const check = vi.fn().mockResolvedValue({ ...forbidden, problem: null });
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(forbidden), checkRepoAccess: check });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить доступ" }));
    expect(await screen.findByText(/запись не подтверждена/)).toBeTruthy();
    expect(screen.queryByText("Проверили: доступ читается.")).toBeNull();
  });

  it("автослияние выключено по умолчанию: включается только с отдельным согласием и версией текста", async () => {
    const on = { ...active, auto_merge: true };
    const set = vi.fn().mockResolvedValue(on);
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(active), setRepoAutoMerge: set });
    await screen.findByText("Выключено: запросы со статьями сливаете вы.");
    await userEvent.click(screen.getByRole("button", { name: "Включить" }));
    const go = screen.getByRole("button", { name: "Включить автоматическое слияние" }) as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    await userEvent.click(screen.getByLabelText(AUTO_MERGE_LABEL));
    await userEvent.click(go);
    expect(set).toHaveBeenCalledWith(true, AUTO_MERGE_VERSION);
    await screen.findByText(/Включено: мы сами сливаем/);
  });

  it("о защите, которую GitHub не применяет, говорим только при согласии с новым текстом", async () => {
    const on = { ...active, auto_merge: true };
    const first = await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(on) });
    await screen.findByText(/Включено: мы сами сливаем/);
    expect(screen.queryByText(/на бесплатном тарифе, GitHub/)).toBeNull();
    first.view.unmount();
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue({ ...on, auto_merge_unenforced: true }) });
    await screen.findByText(/Включено: мы сами сливаем.*на бесплатном тарифе, GitHub защиту и правила не применяет/);
  });

  it("автослияние с прежним текстом: владельцу сказано, что статьи сливает он и как это изменить", async () => {
    const old = { ...active, auto_merge: true, auto_merge_unenforced: false };
    const first = await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(old) });
    await screen.findByText(/на бесплатном тарифе GitHub, запросы со статьями сливаете вы.*выключите автоматическое слияние и включите снова/);
    first.view.unmount();
    await show(member, { getRepoAccess: vi.fn().mockResolvedValue(old) });
    await screen.findByText(/на бесплатном тарифе GitHub, запросы со статьями сливаете вы/);
    expect(screen.queryByText(/включите снова/)).toBeNull();
  });

  it("автослияние выключается одним нажатием", async () => {
    const set = vi.fn().mockResolvedValue(active);
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue({ ...active, auto_merge: true }), setRepoAutoMerge: set });
    await userEvent.click(await screen.findByRole("button", { name: "Выключить" }));
    expect(set).toHaveBeenCalledWith(false);
    await screen.findByText(/Запросы со статьями будут ждать вашего слияния/);
  });

  it("автослияние: страница со старым текстом не включает, а просит обновить; участник только видит", async () => {
    const set = vi.fn();
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue({ ...active, auto_merge_version: "2099-01-01.1" }), setRepoAutoMerge: set });
    await userEvent.click(await screen.findByRole("button", { name: "Включить" }));
    expect(screen.queryByRole("button", { name: "Включить автоматическое слияние" })).toBeNull();
    expect(screen.getAllByRole("button", { name: "Обновить страницу" }).length).toBeGreaterThan(0);
    expect(set).not.toHaveBeenCalled();
  });

  it("автослияние у участника не меняется, устаревшее согласие видно", async () => {
    await show(member, { getRepoAccess: vi.fn().mockResolvedValue({ ...active, auto_merge_outdated: true }) });
    await screen.findByText(/Текст согласия на автоматическое слияние обновился/);
    expect(screen.queryByRole("button", { name: "Включить" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Подтвердить новый текст" })).toBeNull();
  });

  it("текст согласия обновился: владелец подтверждает его без нового токена", async () => {
    const again = vi.fn().mockResolvedValue(active);
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue({ ...active, consent_current: false }), reconfirmRepoConsent: again });
    await screen.findByText(/Текст согласия обновился после того, как вы сохранили доступ/);
    const btn = screen.getAllByRole("button", { name: "Подтвердить новый текст" })[0] as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    await userEvent.click(screen.getAllByLabelText(CONSENT_LABEL)[0]);
    await userEvent.click(btn);
    expect(again).toHaveBeenCalledWith(CONSENT_VERSION);
    await screen.findByText("Новый текст согласия подтвержден.");
    expect(screen.queryByLabelText("Токен")).toBeNull();
  });
});


describe("автопредложение формата статьи (решение 895, часть 4)", () => {
  const high: RepoFormatProposal = { proposed_at: "2026-12-18T10:00:00Z", hash: "h1", source: "detect", confidence: "high", reasons: [], product_code: false, dir: "src/content/blog", file: "{slug}.md", url: "https://a.ru/blog/{slug}/", body: "markdown", sample_url: "https://a.ru/blog/old/", needs_article: false, stale: false };
  const withProposal = (p: Partial<RepoFormatProposal> | null): Access => ({ ...noFormat, proposal: p === null ? null : { ...high, ...p } });

  it("владелец: без предложения detect вызывается один раз, идет текст «Изучаем», затем сводка", async () => {
    let done: (a: Access) => void = () => {};
    const detect = vi.fn().mockReturnValue(new Promise<Access>((r) => (done = r)));
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(noFormat), detectRepoFormat: detect });
    expect(await screen.findByText("Изучаем ваш репозиторий…")).toBeTruthy();
    done(withProposal({}));
    expect(await screen.findByRole("button", { name: "Подтвердить" })).toBeTruthy();
    expect(detect).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/каталог src\/content\/blog, имя файла \{slug\}\.md/)).toBeTruthy();
    expect(screen.getByText("https://a.ru/blog/nazvanie-stati/")).toBeTruthy();
    expect(screen.getByText("по устройству вашего сайта")).toBeTruthy();
    expect(screen.getByText(/Статья выходит после слияния запроса и сборки сайта/)).toBeTruthy();
    const a = screen.getByRole("link", { name: "https://a.ru/blog/old/" });
    expect(a.getAttribute("rel")).toBe("noopener noreferrer");
    expect(a.getAttribute("target")).toBe("_blank");
  });

  it("устаревшее предложение: detect вызывается; свежее: не вызывается", async () => {
    const d1 = vi.fn().mockResolvedValue(withProposal({}));
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(withProposal({ stale: true })), detectRepoFormat: d1 });
    await waitFor(() => expect(d1).toHaveBeenCalledTimes(1));
  });
  it("свежее предложение: автоизучения нет, есть ручной повтор", async () => {
    const d2 = vi.fn().mockResolvedValue(withProposal({}));
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(withProposal({})), detectRepoFormat: d2 });
    await userEvent.click(await screen.findByRole("button", { name: "Изучить репозиторий заново" }));
    await waitFor(() => expect(d2).toHaveBeenCalledTimes(1));
  });

  it("«Проверить доступ» без формата заново изучает репозиторий (решение 895 (4))", async () => {
    const d3 = vi.fn().mockResolvedValue(withProposal({}));
    const check = vi.fn().mockResolvedValue({ ...withProposal({}), problem: null });
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(withProposal({})), detectRepoFormat: d3, checkRepoAccess: check });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить доступ" }));
    await waitFor(() => expect(d3).toHaveBeenCalledTimes(1));
  });
  it("«Проверить доступ» с ошибкой доступа не изучает репозиторий", async () => {
    const d4 = vi.fn().mockResolvedValue(withProposal({}));
    const check = vi.fn().mockResolvedValue({ ...withProposal({}), problem: "network" });
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(withProposal({})), detectRepoFormat: d4, checkRepoAccess: check });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить доступ" }));
    expect(await screen.findByText(/GitHub не ответил/)).toBeTruthy();
    expect(d4).not.toHaveBeenCalled();
  });

  it("429: ждет Retry-After и повторяет один раз", async () => {
    const detect = vi.fn().mockRejectedValueOnce(new ApiRequestError("rate_limited", 429, { retry_after: 1 })).mockResolvedValueOnce(withProposal({}));
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(noFormat), detectRepoFormat: detect });
    expect(await screen.findByRole("button", { name: "Подтвердить" }, { timeout: 4000 })).toBeTruthy();
    expect(detect).toHaveBeenCalledTimes(2);
  });

  it("ошибка detect показывается текстом", async () => {
    const detect = vi.fn().mockRejectedValue(new ApiRequestError("repo_changed", 409));
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(noFormat), detectRepoFormat: detect });
    expect(await screen.findByText(/Репозиторий изменился/)).toBeTruthy();
    expect(detect).toHaveBeenCalledTimes(1);
  });

  it("после сохранения токена со статусом no_format срабатывает автоизучение", async () => {
    const detect = vi.fn().mockResolvedValue(withProposal({}));
    await show(owner, { saveRepoAccess: vi.fn().mockResolvedValue(noFormat), detectRepoFormat: detect });
    await fill();
    await userEvent.click(screen.getByLabelText(CONSENT_LABEL));
    await userEvent.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    await waitFor(() => expect(detect).toHaveBeenCalledTimes(1));
  });

  it("«Подтвердить» отправляет hash и показывает строку об источнике", async () => {
    const confirmRepoFormat = vi.fn().mockResolvedValue({ ...active, format_source: "detect" });
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(withProposal({})), confirmRepoFormat });
    await userEvent.click(await screen.findByRole("button", { name: "Подтвердить" }));
    await waitFor(() => expect(confirmRepoFormat).toHaveBeenCalledWith("h1"));
    expect(await screen.findByText("Формат подтвержден вами по предложению Echo AI.")).toBeTruthy();
  });

  it("источник admin: «Формат настроила команда Echo AI»", async () => {
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue({ ...active, format_source: "admin" }) });
    expect(await screen.findByText("Формат настроила команда Echo AI.")).toBeTruthy();
  });

  it("proposal_changed: текст ошибки и перезагрузка состояния", async () => {
    const get = vi.fn().mockResolvedValue(withProposal({}));
    const confirmRepoFormat = vi.fn().mockRejectedValue(new ApiRequestError("proposal_changed", 409));
    await show(owner, { getRepoAccess: get, confirmRepoFormat });
    await userEvent.click(await screen.findByRole("button", { name: "Подтвердить" }));
    expect(await screen.findByText("Предложение обновилось, проверьте еще раз.")).toBeTruthy();
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
  });

  it("уверенность team: причины словами, кнопки подтверждения нет", async () => {
    const team = withProposal({ confidence: "team", reasons: ["url_unconfirmed", "deploy_on_any_branch", "zzz"] });
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(team) });
    expect(await screen.findByText("Формат проверяет команда Echo AI.")).toBeTruthy();
    expect(screen.getByText(/не нашли опубликованную статью/)).toBeTruthy();
    expect(screen.getByText(/сайт собирается из любой ветки/)).toBeTruthy();
    expect(screen.getByText("нужна ручная проверка")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Подтвердить" })).toBeNull();
  });

  it("не хватает только статьи: говорим это, а не «проверяет команда»", async () => {
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(withProposal({ confidence: "team", reasons: ["url_unconfirmed"], needs_article: true })) });
    expect(await screen.findByText(/Нужна одна статья на сайте/)).toBeTruthy();
    expect(screen.getByText("Нужна статья на сайте")).toBeTruthy();
    expect(screen.queryByText(/проверяет команда|не нашли опубликованную статью/)).toBeNull();
  });

  it("статья стала не нужна, остальное прежнее: экран над карточкой узнает об этом", async () => {
    const team = { confidence: "team" as const, reasons: ["url_unconfirmed"] };
    const onChange = vi.fn();
    const api = { me: async () => owner, getRepoAccess: async () => withProposal({ ...team, needs_article: true }), detectRepoFormat: async () => withProposal({ ...team, needs_article: false }) };
    const Ready = () => (useSession().state.status === "ready" ? <RepoAccess onChange={onChange} /> : null);
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Ready /></MemoryRouter></SessionProvider></ApiProvider>);
    await userEvent.click(await screen.findByRole("button", { name: "Изучить репозиторий заново" }));
    await waitFor(() => expect(onChange).toHaveBeenCalledTimes(1));
  });

  it("участник: сводка без кнопок, detect не вызывается", async () => {
    const detect = vi.fn();
    await show(member, { getRepoAccess: vi.fn().mockResolvedValue(withProposal({})), detectRepoFormat: detect });
    expect(await screen.findByText(/Подтвердить формат может владелец проекта/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Подтвердить" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Изучить репозиторий заново" })).toBeNull();
    expect(detect).not.toHaveBeenCalled();
  });
  it("участник без предложения: detect не вызывается", async () => {
    const detect = vi.fn();
    await show(member, { getRepoAccess: vi.fn().mockResolvedValue(noFormat), detectRepoFormat: detect });
    await screen.findByText(/Пока формат не подтвержден/);
    expect(detect).not.toHaveBeenCalled();
  });

  it("product_code: честный текст и три варианта, подтверждение не запрещено", async () => {
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(withProposal({ product_code: true })) });
    expect(await screen.findByText(/Доступ дает запись во весь репозиторий, в том числе в код/)).toBeTruthy();
    expect(screen.getByText(/обязательная проверка сборки/)).toBeTruthy();
    expect(screen.getByText("отдельный репозиторий статей")).toBeTruthy();
    expect(screen.getByText("блог на поддомене")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Подтвердить" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("небезопасный sample_url (http:, javascript:) не ссылка", async () => {
    for (const bad of ["http://a.ru/blog/old/", "javascript:alert(1)"]) {
      const { view } = await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(withProposal({ sample_url: bad })) });
      await screen.findByRole("button", { name: "Подтвердить" });
      expect(screen.queryByRole("link", { name: bad })).toBeNull();
      expect(view.container.querySelector(`a[href="${bad}"]`)).toBeNull();
      view.unmount();
    }
  });
});

describe("поздний ответ не возвращает прежнее подключение (раунд 14, п. 7, 8, 15)", () => {
  const later = () => {
    let done: (a: Access) => void = () => {};
    let fail: (e: Error) => void = () => {};
    const promise = new Promise<Access>((r, j) => { done = r; fail = j; });
    return { promise, done: (a: Access) => done(a), fail: (e: Error) => fail(e) };
  };
  const off = async () => {
    await userEvent.click(await screen.findByRole("button", { name: "Отключить" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
  };
  const settle = () => new Promise((r) => setTimeout(r, 20));
  const other: Access = { ...active, repo: "acme/new", token_mask: "…B2B2" };

  it.each([
    ["отключили", none, "Не подключено"],
    ["подключен другой", other, "acme/new"],
  ])("определение формата ответило, когда %s: на экране новое состояние", async (_n, next, text) => {
    const slow = later();
    const disconnectRepoAccess = vi.fn().mockResolvedValue({ remote_revoked: true });
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValueOnce(noFormat).mockResolvedValue(next), detectRepoFormat: vi.fn().mockReturnValue(slow.promise), disconnectRepoAccess });
    await screen.findByText("Изучаем ваш репозиторий…");
    await off();
    await screen.findByText(text);
    slow.done({ ...noFormat, checked_at: "2026-12-15T10:00:00Z" });
    await settle();
    expect(screen.getByText(text)).toBeTruthy();
    expect(screen.queryByText("acme/site")).toBeNull();
    expect(screen.queryByText("Изучаем ваш репозиторий…")).toBeNull();
  });

  it("ответ до перечитывания после отключения тоже не показываем, и ошибку прежнего изучения тоже", async () => {
    const slow = later();
    const reread = later();
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValueOnce(noFormat).mockReturnValue(reread.promise), detectRepoFormat: vi.fn().mockReturnValue(slow.promise), disconnectRepoAccess: vi.fn().mockResolvedValue({ remote_revoked: true }) });
    await screen.findByText("Изучаем ваш репозиторий…");
    await off();
    await screen.findByText(REMOTE_OK);
    slow.done({ ...noFormat, repo: "acme/late" });
    await settle();
    expect(screen.queryByText("acme/late")).toBeNull();
    reread.done(none);
    expect(await screen.findByText("Не подключено")).toBeTruthy();
  });

  it("ошибка изучения прежнего репозитория после отключения не показывается", async () => {
    const slow = later();
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValueOnce(noFormat).mockResolvedValue(none), detectRepoFormat: vi.fn().mockReturnValue(slow.promise), disconnectRepoAccess: vi.fn().mockResolvedValue({ remote_revoked: true }) });
    await screen.findByText("Изучаем ваш репозиторий…");
    await off();
    await screen.findByText("Не подключено");
    slow.fail(new ApiRequestError("no_access", 409));
    await settle();
    expect(document.querySelector(".banner.crit")).toBeNull();
  });

  it("новый репозиторий без формата изучается сам, ответ о прежнем его не прерывает", async () => {
    const first = later();
    const second = later();
    const detect = vi.fn().mockReturnValueOnce(first.promise).mockReturnValue(second.promise);
    const next: Access = { ...noFormat, repo: "acme/new", token_mask: "…B2B2" };
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValueOnce(noFormat).mockResolvedValue(next), detectRepoFormat: detect, disconnectRepoAccess: vi.fn().mockResolvedValue({ remote_revoked: true }) });
    await screen.findByText("Изучаем ваш репозиторий…");
    await off();
    await screen.findByText("acme/new");
    await waitFor(() => expect(detect).toHaveBeenCalledTimes(2));
    first.done(noFormat);
    await settle();
    expect(screen.getByText("acme/new")).toBeTruthy();
    expect(screen.getByText("Изучаем ваш репозиторий…")).toBeTruthy();
  });

  it("подтверждение формата, ответившее после отключения, подключение не возвращает", async () => {
    const slow = later();
    const proposal: RepoFormatProposal = { proposed_at: "2026-12-18T10:00:00Z", hash: "h1", source: "detect", confidence: "high", reasons: [], product_code: false, dir: "d", file: "{slug}.md", url: "https://a.ru/blog/{slug}/", body: "markdown", sample_url: null, needs_article: false, stale: false };
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValueOnce({ ...noFormat, proposal }).mockResolvedValue(none), confirmRepoFormat: vi.fn().mockReturnValue(slow.promise), disconnectRepoAccess: vi.fn().mockResolvedValue({ remote_revoked: true }) });
    await userEvent.click(await screen.findByRole("button", { name: "Подтвердить" }));
    await off();
    await screen.findByText("Не подключено");
    slow.done(active);
    await settle();
    expect(screen.getByText("Не подключено")).toBeTruthy();
  });

  it.each(["superseded", "site_changed"])("сохранение опоздало (%s): текст и действующее подключение", async (code) => {
    const getRepoAccess = vi.fn().mockResolvedValueOnce(none).mockResolvedValue(other);
    await show(owner, { getRepoAccess, saveRepoAccess: vi.fn().mockRejectedValue(new ApiRequestError(code, 409)) });
    await fill();
    await userEvent.click(screen.getByLabelText(CONSENT_LABEL));
    await userEvent.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    expect(await screen.findByText("acme/new")).toBeTruthy();
    expect(screen.getByText(code === "superseded" ? /Это подключение не сохранено/ : /Адрес сайта в кабинете изменился/)).toBeTruthy();
  });

  it("проверка вернула отказ: «доступ читается» рядом с ним не пишем", async () => {
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(active), checkRepoAccess: vi.fn().mockResolvedValue({ ...active, status: "needs_action", reason: "token_invalid", problem: null }) });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить доступ" }));
    expect(await screen.findByText(/GitHub не принимает этот токен/)).toBeTruthy();
    expect(screen.queryByText("Проверили: доступ читается.")).toBeNull();
  });

  it("тот же репозиторий сохранили заново, пока шло изучение: изучаем заново, форма не остается без предложения", async () => {
    const first = later();
    const detect = vi.fn().mockReturnValueOnce(first.promise).mockReturnValue(later().promise);
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(noFormat), detectRepoFormat: detect, saveRepoAccess: vi.fn().mockResolvedValue(noFormat) });
    await userEvent.click(await screen.findByRole("button", { name: "Заменить токен" }));
    await fill();
    await userEvent.click(screen.getByLabelText(CONSENT_LABEL));
    await userEvent.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    await waitFor(() => expect(detect).toHaveBeenCalledTimes(2));
    expect(screen.getByText("Изучаем ваш репозиторий…")).toBeTruthy();
  });

  it.each([["отключен", none, "Не подключено"], ["к другому репозиторию", { ...noFormat, repo: "acme/site2" }, "acme/site2"]])("ответ изучения не отменяет чтение, начатое позже него (доступ %s)", async (_n, next, text) => {
    const slow = later();
    const reread = later();
    const getRepoAccess = vi.fn().mockResolvedValueOnce(noFormat).mockReturnValueOnce(reread.promise).mockResolvedValue(next);
    await show(owner, { getRepoAccess, detectRepoFormat: vi.fn().mockReturnValueOnce(slow.promise).mockReturnValue(later().promise), checkRepoAccess: vi.fn().mockRejectedValue(new ApiRequestError("not_connected", 409)) });
    await screen.findByText("Изучаем ваш репозиторий…");
    await userEvent.click(screen.getByRole("button", { name: "Проверить доступ" }));
    await waitFor(() => expect(getRepoAccess).toHaveBeenCalledTimes(2));
    slow.done({ ...noFormat, checked_at: "2026-12-15T10:00:00Z" });
    expect(await screen.findByText(text)).toBeTruthy();
    reread.done(noFormat); // чтение, замененное новым, на экран не попадает
    await settle();
    expect(screen.getByText(text)).toBeTruthy();
  });

  it("ответ о подтверждении формата не отменяет чтение, начатое позже него", async () => {
    const slow = later();
    const proposal: RepoFormatProposal = { proposed_at: "2026-12-18T10:00:00Z", hash: "h1", source: "detect", confidence: "high", reasons: [], product_code: false, dir: "d", file: "{slug}.md", url: "https://a.ru/blog/{slug}/", body: "markdown", sample_url: null, needs_article: false, stale: false };
    const getRepoAccess = vi.fn().mockResolvedValueOnce({ ...noFormat, proposal }).mockReturnValueOnce(later().promise).mockResolvedValue(none);
    await show(owner, { getRepoAccess, confirmRepoFormat: vi.fn().mockReturnValue(slow.promise), checkRepoAccess: vi.fn().mockRejectedValue(new ApiRequestError("not_connected", 409)) });
    await userEvent.click(await screen.findByRole("button", { name: "Подтвердить" }));
    await userEvent.click(screen.getByRole("button", { name: "Проверить доступ" }));
    await waitFor(() => expect(getRepoAccess).toHaveBeenCalledTimes(2));
    slow.done(active);
    expect(await screen.findByText("Не подключено")).toBeTruthy();
  });

  it("ответ «Проверить доступ» не отменяет чтение, начатое позже него, и об итоге не говорит", async () => {
    const slow = later();
    const checking = later();
    const getRepoAccess = vi.fn().mockResolvedValueOnce(noFormat).mockReturnValueOnce(later().promise).mockResolvedValue(none);
    await show(owner, { getRepoAccess, detectRepoFormat: vi.fn().mockReturnValue(slow.promise), checkRepoAccess: vi.fn().mockReturnValue(checking.promise) });
    await screen.findByText("Изучаем ваш репозиторий…");
    await userEvent.click(screen.getByRole("button", { name: "Проверить доступ" }));
    slow.fail(new ApiRequestError("not_connected", 409));
    await waitFor(() => expect(getRepoAccess).toHaveBeenCalledTimes(2));
    checking.done(noFormat);
    expect(await screen.findByText("Не подключено")).toBeTruthy();
    expect(screen.queryByText("Проверили: доступ читается.")).toBeNull();
  });

  it("ответ о новом согласии не отменяет чтение, начатое позже него", async () => {
    const slow = later();
    const consenting = later();
    const old = { ...noFormat, consent_current: false };
    const getRepoAccess = vi.fn().mockResolvedValueOnce(old).mockReturnValueOnce(later().promise).mockResolvedValue(none);
    const reconfirmRepoConsent = vi.fn().mockReturnValue(consenting.promise);
    await show(owner, { getRepoAccess, detectRepoFormat: vi.fn().mockReturnValue(slow.promise), reconfirmRepoConsent });
    await screen.findByText("Изучаем ваш репозиторий…");
    await userEvent.click(screen.getAllByLabelText(CONSENT_LABEL)[0]);
    await userEvent.click(screen.getAllByRole("button", { name: "Подтвердить новый текст" })[0]);
    await waitFor(() => expect(reconfirmRepoConsent).toHaveBeenCalledTimes(1));
    slow.fail(new ApiRequestError("not_connected", 409));
    await waitFor(() => expect(getRepoAccess).toHaveBeenCalledTimes(2));
    consenting.done(noFormat);
    expect(await screen.findByText("Не подключено")).toBeTruthy();
  });

  it("чтение не удалось: ответ изучения показываем без нового чтения", async () => {
    const slow = later();
    const getRepoAccess = vi.fn().mockResolvedValueOnce(noFormat).mockRejectedValue(new ApiRequestError("network", 0));
    await show(owner, { getRepoAccess, detectRepoFormat: vi.fn().mockReturnValue(slow.promise), checkRepoAccess: vi.fn().mockRejectedValue(new ApiRequestError("not_connected", 409)) });
    await screen.findByText("Изучаем ваш репозиторий…");
    await userEvent.click(screen.getByRole("button", { name: "Проверить доступ" }));
    await waitFor(() => expect(getRepoAccess).toHaveBeenCalledTimes(2));
    await settle();
    slow.done({ ...noFormat, repo: "acme/site" });
    expect(await screen.findByText("acme/site")).toBeTruthy();
    expect(getRepoAccess).toHaveBeenCalledTimes(2);
  });

  it("после отключения прежний репозиторий заново не изучается", async () => {
    const detect = vi.fn().mockReturnValue(later().promise);
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValueOnce(noFormat).mockReturnValue(later().promise), detectRepoFormat: detect, disconnectRepoAccess: vi.fn().mockResolvedValue({ remote_revoked: true }) });
    await screen.findByText("Изучаем ваш репозиторий…");
    await off();
    await screen.findByText(REMOTE_OK);
    await settle();
    expect(detect).toHaveBeenCalledTimes(1);
  });

  it("проверка показала другой репозиторий без формата: изучение одно", async () => {
    const detect = vi.fn().mockReturnValue(later().promise);
    await show(owner, { getRepoAccess: vi.fn().mockResolvedValue(active), detectRepoFormat: detect, checkRepoAccess: vi.fn().mockResolvedValue({ ...noFormat, repo: "acme/new", problem: null }) });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить доступ" }));
    await screen.findByText("acme/new");
    await settle();
    expect(detect).toHaveBeenCalledTimes(1);
  });
});
