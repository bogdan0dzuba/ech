import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me, type RepoAccess as Access } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { AUTO_MERGE_LABEL, AUTO_MERGE_VERSION, CONSENT_LABEL, CONSENT_RISKS, CONSENT_VERSION } from "../repoAccess";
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
const none: Access = { status: "none", reason: null, repo: null, token_mask: null, expires_at: null, checked_at: null, format: null, consent_version: VERSION, consent_current: true, auto_merge: false, auto_merge_outdated: false, auto_merge_version: AUTO_MERGE_VERSION, method: null, app_available: false, app_consent_version: "", app_page: null };
const noFormat: Access = { ...none, status: "no_format", repo: "acme/site", token_mask: "…A1A1", expires_at: "2027-06-01T00:00:00Z", checked_at: "2026-12-14T10:00:00Z" };
const active: Access = { ...noFormat, status: "active", format: { dir: "src/content/blog", url: "https://a.ru/blog/{slug}/" } };
const TOKEN = "github_pat_" + "A1".repeat(20);

function Ready({ hide = false }: { hide?: boolean }) {
  const { state } = useSession();
  return state.status === "ready" ? <RepoAccess hideWhenNone={hide} /> : null;
}
async function show(me: Me, over: Record<string, unknown> = {}, hide = false) {
  const api = { me: vi.fn().mockResolvedValue(me), getRepoAccess: vi.fn().mockResolvedValue(none), ...over };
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

  it("«Скопировать для ИИ» не содержит токена, даже если он уже введен", async () => {
    await show(owner);
    await fill();
    const text = document.querySelector("[data-ai-task] pre")?.textContent ?? "";
    expect(text).toContain("Fine-grained");
    expect(text).not.toContain(TOKEN);
  });

  it("сохранение отправляет версию согласия, стирает поле токена и показывает маску без токена", async () => {
    const save = vi.fn().mockResolvedValue(noFormat);
    const { view } = await show(owner, { saveRepoAccess: save });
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
    expect((await screen.findAllByText(/Текст согласия обновился/)).length).toBeGreaterThan(0);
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

