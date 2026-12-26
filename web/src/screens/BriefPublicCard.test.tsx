import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { SessionProvider, useSession } from "../auth/session";
import { normalizeBriefPublic } from "../api/client";
import { ApiRequestError, type Api, type BriefExports, type BriefPublic, type Me } from "../api/types";
import BriefPublicPanel, { briefPublicErrorText } from "../admin/BriefPublic";
import { briefExportErrorText } from "../admin/BriefExports";
import BriefPublicCard, { briefChangedAfterExport, briefPublicProblems } from "./BriefPublicCard";

const base: BriefPublic = {
  text: "# Облачный бриф\n\n## Компания\n\nВентПром\n",
  sha: "abc123def456",
  full_sha: "abc123def456".padEnd(64, "0"),
  findings: [],
  missing: [],
  ready: true,
  approved: false,
  approved_at: null,
  exported_sha: null,
  exported_at: null,
  deletion_pending: false,
  schema_version: 2,
  path: null,
};
const RECIPIENTS: BriefExports["recipients"] = [
  { id: "ech-content", label: "закрытый репозиторий содержимого клиентов ech-content (GitHub)" },
  { id: "ech", label: "публичный репозиторий ech (GitHub), только собственный клиент Echo AI" },
];
const journal = (items: BriefExports["items"] = [], can_mark = true): BriefExports => ({
  can_mark,
  schema_version: 1,
  recipients: RECIPIENTS,
  outstanding: items.filter((i) => !i.copy_deleted_at).length,
  items,
});
const entry = (over: Partial<BriefExports["items"][number]> = {}): BriefExports["items"][number] => ({
  id: "e1", sha: "abc123def456", schema_version: 1, fields: ["company", "services", "regions"], recipient: "ech-content",
  recipient_label: RECIPIENTS[0].label, path: "content/c-1/brief-public.md", approved_at: "2026-12-14T09:00:00Z",
  exported_at: "2026-12-14T09:01:00Z", copy_deleted_at: null, ...over,
});

describe("облачный бриф: нормализация", () => {
  it("мусорный ответ не принимается, неизвестные поля находок отбрасываются", () => {
    expect(() => normalizeBriefPublic({})).toThrow();
    const v = normalizeBriefPublic({ ...base, findings: [{ field: "experience", kind: "ФИО" }, { field: "nope", kind: "x" }, 5], missing: ["company", "zzz"], ready: "yes" });
    expect(v.findings).toEqual([{ field: "experience", kind: "ФИО" }]);
    expect(v.path).toBeNull();
    expect(normalizeBriefPublic({ ...base, path: "content/c-1a2b/brief-public.md" }).path).toBe("content/c-1a2b/brief-public.md");
    expect(normalizeBriefPublic({ ...base, path: "content/../x/brief-public.md" }).path).toBeNull();
    expect(v.missing).toEqual(["company"]);
    expect(v.ready).toBe(false); // только строгое true
    expect(v.exported_at).toBeNull(); // нет данных, не дата
    expect(v.deletion_pending).toBe(false);
  });

  it("deletion_pending только строгое true", () => {
    expect(normalizeBriefPublic({ ...base, deletion_pending: true }).deletion_pending).toBe(true);
    expect(normalizeBriefPublic({ ...base, deletion_pending: "true" }).deletion_pending).toBe(false);
    expect(normalizeBriefPublic({ ...base, deletion_pending: 1 }).deletion_pending).toBe(false);
  });
});

describe("облачный бриф: слова для клиента", () => {
  it("находки и недостающие поля называются по-русски", () => {
    const p = briefPublicProblems({ findings: [{ field: "experience", kind: "телефон" }], missing: ["regions"] });
    expect(p[0]).toContain("«Опыт компании»");
    expect(p[0]).toContain("телефон");
    expect(p[1]).toContain("«Регионы работы»");
  });
});

describe("облачный бриф: секреты", () => {
  it("называет пароль и ключ доступа, а не личные данные", () => {
    const p = briefPublicProblems({ findings: [{ field: "facts", kind: "секрет" }], missing: [] });
    expect(p[0]).toContain("пароль, логин или ключ доступа");
    expect(p[0]).not.toContain("личные данные");
  });
});

describe("облачный бриф: смешение букв", () => {
  it("свой текст, без совета «в контакты»", () => {
    const p = briefPublicProblems({ findings: [{ field: "company", kind: "смешение букв" }], missing: [] });
    expect(p[0]).toContain("другого алфавита");
    expect(p[0]).not.toContain("Контакт для связи");
  });
});

describe("карточка «Бриф для ИИ-автора»", () => {
  const show = (v: BriefPublic | Error) =>
    render(
      <ApiProvider api={{ getBriefPublic: vi.fn().mockImplementation(() => (v instanceof Error ? Promise.reject(v) : Promise.resolve(v))) } as unknown as Api}>
        <BriefPublicCard version="v1" />
      </ApiProvider>,
    );

  it("готовый бриф: ждет подтверждения, служебного (хеш, выгрузка) клиенту нет", async () => {
    show(base);
    expect(await screen.findByText("Ждет подтверждения")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/abc123def456|Версия и выгрузка/);
    expect(document.body.textContent).not.toMatch(/владел/);
  });

  it("находка ПДн: «Не готов» и причина", async () => {
    show({ ...base, ready: false, findings: [{ field: "experience", kind: "ФИО" }] });
    expect(await screen.findByText("Не готов")).toBeTruthy();
    expect(screen.getByText(/«Опыт компании»: похоже на личные данные \(ФИО\)/)).toBeTruthy();
  });

  it("правка после выгрузки: сказано, по каким сведениям пишутся статьи и когда начнут действовать новые", async () => {
    show({ ...base, exported_sha: "111111111111", exported_at: "2026-12-14T09:01:00Z" });
    expect(await screen.findByText("Статьи пока пишутся по прежним сведениям, новые начнут действовать после подтверждения.")).toBeTruthy();
    expect(document.body.textContent).not.toContain("111111111111");
  });

  it("выгружена текущая версия или выгрузки не было: предупреждения нет", async () => {
    const { unmount } = show({ ...base, exported_sha: "abc123def456", exported_at: "2026-12-14T09:01:00Z" });
    expect(await screen.findByText("Ждет подтверждения")).toBeTruthy();
    expect(screen.queryByText(/по прежним/)).toBeNull();
    unmount();
    show(base);
    expect(await screen.findByText("Ждет подтверждения")).toBeTruthy();
    expect(screen.queryByText(/по прежним/)).toBeNull();
  });

  it("нет данных о версии выгрузки: ничего не утверждаем", () => {
    expect(briefChangedAfterExport({ sha: "a", exported_sha: null, exported_at: "2026-12-14T09:01:00Z" })).toBe(false);
  });

  it("ошибка загрузки показывается", async () => {
    show(new ApiRequestError("server_error", 500));
    expect(await screen.findByText("Не удалось загрузить текст для ИИ-автора")).toBeTruthy();
  });
});

describe("панель владельца: просмотр и выгрузка", () => {
  const open = (api: Partial<Api>) =>
    render(
      <ApiProvider api={{ getClientBriefExports: vi.fn().mockResolvedValue(journal()), ...api } as unknown as Api}>
        <BriefPublicPanel clientId="c1" onClose={() => {}} />
      </ApiProvider>,
    );

  const read = async (name = "Прочитать и одобрить") => fireEvent.click(await screen.findByRole("button", { name }));

  it("выгрузка закрыта, пока версия не просмотрена; после просмотра выдает текст файла", async () => {
    const approved = { ...base, approved: true, approved_at: "2026-12-14T09:00:00Z" };
    const exportClientBriefPublic = vi.fn().mockResolvedValue({ ...approved, exported_sha: base.sha, exported_at: "2026-12-14T09:01:00Z", path: "content/c-7f3a9b21/brief-public.md" });
    const approveClientBriefPublic = vi.fn().mockResolvedValue(approved);
    open({ getClientBriefPublic: vi.fn().mockResolvedValue(base), approveClientBriefPublic, exportClientBriefPublic });
    const exp = (await screen.findByText("Выгрузить файл")) as HTMLButtonElement;
    expect(exp.disabled).toBe(true);
    // одобрить можно только открытый текст
    expect(screen.queryByRole("button", { name: "Одобрить" })).toBeNull();
    expect(screen.queryByText(/## Компания/)).toBeNull();
    await read();
    expect(screen.getByText(/## Компания/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Одобрить" }));
    await screen.findByText(/Одобрены \d/);
    expect(screen.queryByRole("button", { name: "Одобрить" })).toBeNull();
    expect(screen.queryByText(/## Компания/)).toBeNull(); // дело сделано, текст свернулся
    expect(approveClientBriefPublic).toHaveBeenCalledWith("c1", "abc123def456".padEnd(64, "0"));
    expect((screen.getByRole("button", { name: "Выгрузить файл" }) as HTMLButtonElement).disabled).toBe(true); // получатель не выбран
    fireEvent.click(screen.getByLabelText(/ech-content/));
    fireEvent.click(screen.getByRole("button", { name: "Выгрузить файл" }));
    expect(await screen.findByText(/Скачайте файл и положите/)).toBeTruthy();
    expect(screen.getByText("content/c-7f3a9b21/brief-public.md")).toBeTruthy(); // точный каталог клиента, а не «<клиент>» (Issue #320)
    expect(exportClientBriefPublic).toHaveBeenCalledWith("c1", "abc123def456".padEnd(64, "0"), "ech-content");
  });

  it("случайный slug: предупреждение, что имя заменится из адреса сайта, «Выгрузить файл» открыта (решение 825: имя назначает сервер при выгрузке); у читаемого slug предупреждения нет (Issue #696)", async () => {
    const approved = { ...base, approved: true, approved_at: "2026-12-14T09:00:00Z" };
    const { unmount } = open({ getClientBriefPublic: vi.fn().mockResolvedValue({ ...approved, path: "content/c-7f3a9b21/brief-public.md" }) });
    expect(await screen.findByText(/Имя папки клиента пока случайное \(c-xxxxxxxx\)\. При выгрузке оно само сменится на имя по адресу сайта/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText(/ech-content/));
    expect((screen.getByRole("button", { name: "Выгрузить файл" }) as HTMLButtonElement).disabled).toBe(false);
    unmount();
    open({ getClientBriefPublic: vi.fn().mockResolvedValue({ ...approved, path: "content/ventprom/brief-public.md" }) });
    fireEvent.click(await screen.findByLabelText(/ech-content/));
    expect((screen.getByRole("button", { name: "Выгрузить файл" }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByText(/Имя папки клиента пока случайное/)).toBeNull();
  });

  it("журнал выгрузки: копии вне России и отметка «Копия удалена»", async () => {
    const markBriefCopyDeleted = vi.fn().mockResolvedValue(journal([entry({ copy_deleted_at: "2026-12-15T10:00:00Z" })]));
    open({ getClientBriefPublic: vi.fn().mockResolvedValue(base), getClientBriefExports: vi.fn().mockResolvedValue(journal([entry()])), markBriefCopyDeleted });
    expect(await screen.findByText(/не отмеченных удаленными: 1/)).toBeTruthy();
    expect(screen.getByText("content/c-1/brief-public.md")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Копия удалена" }));
    expect(markBriefCopyDeleted).not.toHaveBeenCalled(); // отметка необратима: сначала подтверждение
    fireEvent.click(screen.getByRole("button", { name: "Отмена" }));
    expect(screen.queryByRole("button", { name: "Да, удалена" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Копия удалена" }));
    fireEvent.click(screen.getByRole("button", { name: "Да, удалена" }));
    expect(await screen.findByText(/не отмеченных удаленными: 0/)).toBeTruthy();
    expect(markBriefCopyDeleted).toHaveBeenCalledWith("e1");
    expect(screen.queryByRole("button", { name: "Копия удалена" })).toBeNull();
  });

  it("журнал без права отметки: кнопки нет, копия «не удалена»", async () => {
    open({ getClientBriefPublic: vi.fn().mockResolvedValue(base), getClientBriefExports: vi.fn().mockResolvedValue(journal([entry()], false)) });
    expect(await screen.findByText("не удалена")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Копия удалена" })).toBeNull();
  });

  it("публичный репозиторий для внешнего клиента: понятный отказ", () => {
    expect(briefPublicErrorText(new ApiRequestError("recipient_not_allowed", 409))).toMatch(/ech-content/);
    expect(briefPublicErrorText(new ApiRequestError("bad_recipient", 422))).toMatch(/куда выгрузить/);
    expect(briefExportErrorText(new ApiRequestError("copy_already_deleted", 409))).toMatch(/уже отмечена/);
  });

  it("находки закрывают просмотр и выгрузку", async () => {
    open({ getClientBriefPublic: vi.fn().mockResolvedValue({ ...base, ready: false, findings: [{ field: "facts", kind: "email" }] }) });
    await read("Посмотреть текст");
    expect((screen.getByRole("button", { name: "Одобрить" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Выгрузить файл" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("действующая заявка на удаление: баннер, просмотр и выгрузка закрыты, текст читается", async () => {
    const approved = { ...base, approved: true, approved_at: "2026-12-14T09:00:00Z", deletion_pending: true };
    const approveClientBriefPublic = vi.fn();
    const exportClientBriefPublic = vi.fn();
    open({ getClientBriefPublic: vi.fn().mockResolvedValue(approved), approveClientBriefPublic, exportClientBriefPublic });
    expect(await screen.findByText(/Клиент подал заявку на удаление данных, выгрузка закрыта/)).toBeTruthy();
    await read("Посмотреть текст");
    expect(screen.queryByRole("button", { name: "Одобрить" })).toBeNull();
    expect((screen.getByRole("button", { name: "Выгрузить файл" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/## Компания/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Выгрузить файл" }));
    expect(exportClientBriefPublic).not.toHaveBeenCalled();
    expect(approveClientBriefPublic).not.toHaveBeenCalled();
  });

  it.each([
    ["проверка стала строже", { ready: false }, "Не готовы"],
    ["заявка на удаление, файл уже выгружен", { deletion_pending: true, exported_sha: base.sha, exported_at: "2026-12-14T09:01:00Z" }, "Одобрены"],
  ])("одобренный текст, который сервер не передаст (%s): не обещаем, что он уйдет автору", async (_, over, badge) => {
    open({ getClientBriefPublic: vi.fn().mockResolvedValue({ ...base, approved: true, approved_at: "2026-12-14T09:00:00Z", ...over }) });
    expect(await screen.findByText(/Одобрены \d/)).toBeTruthy();
    expect(screen.getByText(badge)).toBeTruthy();
    expect(screen.queryByText(/Уходят автору|По ним пишутся/)).toBeNull();
  });

  it("одобрено, готово, ничего не держит: уходит автору само", async () => {
    open({ getClientBriefPublic: vi.fn().mockResolvedValue({ ...base, approved: true, approved_at: "2026-12-14T09:00:00Z" }) });
    expect(await screen.findByText(/Уходят автору статей сами/)).toBeTruthy();
    expect(screen.getByText("Одобрены")).toBeTruthy();
  });

  it("заявка на удаление у неодобренной версии: текст читается, одобрить нельзя", async () => {
    open({ getClientBriefPublic: vi.fn().mockResolvedValue({ ...base, deletion_pending: true }) });
    await read("Посмотреть текст");
    expect((screen.getByRole("button", { name: "Одобрить" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("версия сменилась, пока текст открыт: новую нужно прочитать заново", async () => {
    const next = { ...base, text: "## Компания\nНовый текст", full_sha: "b".repeat(64) };
    const approveClientBriefPublic = vi.fn().mockRejectedValue(new ApiRequestError("stale", 409));
    open({ getClientBriefPublic: vi.fn().mockResolvedValueOnce(base).mockResolvedValue(next), approveClientBriefPublic });
    await read();
    fireEvent.click(screen.getByRole("button", { name: "Одобрить" }));
    await read();
    expect(screen.getByText(/Новый текст/)).toBeTruthy();
    expect(approveClientBriefPublic).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["ждет одобрения", {}, /автор будет писать статьи/, /пишутся/],
    ["не готовы", { ready: false, missing: ["company"] }, /обязательн|заполн/i, /автор будет писать|пишутся статьи/],
    ["одобрены, автору еще не ушли", { approved: true }, /Уходят автору статей сами/, /пишутся/],
    ["одобрены и ушли", { approved: true, exported_at: "2026-12-14T09:01:00Z", exported_sha: base.sha }, /По ним пишутся статьи/, /прежней/],
    ["одобрены, но пишут по прежним", { approved: true, exported_at: "2026-12-14T09:01:00Z", exported_sha: "old" }, /Уходят автору статей сами.*по прежней версии/, /По ним пишутся/],
  ])("по какой версии пишутся статьи: %s", async (_name, over, yes, no) => {
    open({ getClientBriefPublic: vi.fn().mockResolvedValue({ ...base, ...over }) });
    await screen.findByRole("heading", { name: "Сведения о компании" });
    expect(document.body.textContent).toMatch(yes);
    expect(document.body.textContent).not.toMatch(no);
  });

  it("заявка пришла, пока панель открыта: после 409 экран перечитывается и показывает баннер", async () => {
    const getClientBriefPublic = vi.fn().mockResolvedValueOnce(base).mockResolvedValue({ ...base, deletion_pending: true });
    const approveClientBriefPublic = vi.fn().mockRejectedValue(new ApiRequestError("deletion_pending", 409));
    open({ getClientBriefPublic, approveClientBriefPublic });
    await read();
    fireEvent.click(screen.getByRole("button", { name: "Одобрить" }));
    expect(await screen.findByText(/Клиент подал заявку на удаление данных, выгрузка закрыта/)).toBeTruthy();
    expect(getClientBriefPublic).toHaveBeenCalledTimes(2);
  });

  it("без заявки баннера нет", async () => {
    open({ getClientBriefPublic: vi.fn().mockResolvedValue(base) });
    await screen.findByRole("button", { name: "Прочитать и одобрить" });
    expect(screen.queryByText(/заявку на удаление данных/)).toBeNull();
  });

  it("коды отказов объяснены", () => {
    expect(briefPublicErrorText(new ApiRequestError("deletion_pending", 409))).toContain("заявку на удаление");
    expect(briefPublicErrorText(new ApiRequestError("stale", 409))).toContain("изменился");
    expect(briefPublicErrorText(new ApiRequestError("pii_found", 409))).toContain("личные данные");
    expect(briefPublicErrorText(new ApiRequestError("not_approved", 409))).toContain("Одобрить");
    expect(briefPublicErrorText(new ApiRequestError("super_admin_only", 403))).toContain("суперадмин");
  });
});

describe("бриф наверху настроек: свернутая карточка", () => {
  const owner: Me = {
    user: { id: "u", display_name: "Иван", yandex_login: null, email: "i@example.ru", yandex_linked: false },
    client: { id: "c", name: "ВентПром", slug: "v" },
    platform_role: "client",
    membership_role: "owner",
    admin_sections: [],
    connections: [],
    site: null,
  };
  const CONSENT = "Подтвердить бриф для ИИ";
  function Ready({ children }: { children: React.ReactNode }) {
    return useSession().state.status === "ready" ? <>{children}</> : null;
  }
  function show(v: BriefPublic, dirty = false, getBriefPublic = vi.fn().mockResolvedValue(v), compact = true) {
    const approveBriefPublic = vi.fn();
    const api = { me: vi.fn().mockResolvedValue(owner), getBriefPublic, approveBriefPublic } as unknown as Api;
    const tree = (version: string) => (
      <ApiProvider api={api}>
        <SessionProvider>
          <Ready>
            <BriefPublicCard compact={compact} version={version} dirty={dirty} />
          </Ready>
        </SessionProvider>
      </ApiProvider>
    );
    const view = render(tree("v1"));
    return { approveBriefPublic, reload: () => view.rerender(tree("v2")) };
  }

  const consentButton = (name = CONSENT) => screen.getByRole("button", { name }) as HTMLButtonElement;

  it("согласие и кнопка появляются только после раскрытия, раскрытие ничего не подтверждает", async () => {
    const { approveBriefPublic } = show(base);
    const open = await screen.findByRole("button", { name: "Прочитать и подтвердить" });
    expect(screen.queryByRole("button", { name: CONSENT })).toBeNull();
    fireEvent.click(open);
    expect(screen.getByRole("button", { name: CONSENT })).toBeTruthy();
    expect(approveBriefPublic).not.toHaveBeenCalled();
  });

  it("несохраненные правки: предупреждение видно без раскрытия, блок согласия на месте, подтвердить нельзя", async () => {
    const { approveBriefPublic } = show(base, true);
    expect(await screen.findByText(/Есть несохраненные правки/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Посмотреть текст" }));
    expect(consentButton().disabled).toBe(true);
    fireEvent.click(consentButton());
    expect(approveBriefPublic).not.toHaveBeenCalled();
  });

  it("несохраненные правки на проверке брифа в мастере: кнопки согласия нет", async () => {
    show(base, true, undefined, false);
    expect(await screen.findByText(/Сначала сохраните все правки/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: CONSENT })).toBeNull();
  });

  it.each([[null, "Сведения подтверждены, передадим их автору статей."], [base.sha, "Статьи пишутся по этим сведениям."], ["old", "Статьи пока пишутся по прежним сведениям, эти начнут действовать после передачи автору."]])("подтверждено, у автора %s: одна верная строка", async (exported_sha, text) => {
    show({ ...base, approved: true, approved_at: "2026-12-14T09:00:00Z", exported_sha, exported_at: exported_sha && "2026-12-14T09:01:00Z" });
    expect(await screen.findByText(text)).toBeTruthy();
    expect(screen.getAllByText(/^(Статьи|Сведения подтв)/)).toHaveLength(1);
  });

  it("подтвержденный текст перестал проходить проверку: не обещаем передать его автору", async () => {
    show({ ...base, approved: true, approved_at: "2026-12-14T09:00:00Z", ready: false });
    expect(await screen.findByText(/передать их автору статей нельзя/)).toBeTruthy();
    expect(screen.queryByText(/передадим их автору/)).toBeNull();
  });

  it.each([["проверка стала строже", { ready: false }], ["заявка на удаление", { deletion_pending: true }]])("новая версия подтверждена, но не уйдет автору (%s): статьи по прежним сведениям, без обещания передать", async (_, over) => {
    for (const compact of [true, false]) {
      show({ ...base, approved: true, approved_at: "2026-12-14T09:00:00Z", exported_sha: "old", exported_at: "2026-12-13T09:00:00Z", ...over }, false, undefined, compact);
      await screen.findByRole("heading", { name: "Бриф для ИИ-автора" });
      if (!compact || !("deletion_pending" in over)) expect(document.body.textContent).toContain("по прежним сведениям"); // свернутая карточка при удалении говорит только о заявке
      expect(document.body.textContent).not.toMatch(/начнут действовать после/);
      cleanup();
    }
  });

  it("версия подтверждена: блок в настройках не пропадает, кнопка выключена", async () => {
    const { approveBriefPublic } = show({ ...base, approved: true, approved_at: "2026-12-14T09:00:00Z" });
    fireEvent.click(await screen.findByRole("button", { name: "Посмотреть текст" }));
    expect(consentButton("Бриф подтвержден").disabled).toBe(true);
    fireEvent.click(consentButton("Бриф подтвержден"));
    expect(approveBriefPublic).not.toHaveBeenCalled();
  });

  it("подтвержденная версия и несохраненные правки: кнопка не называет бриф подтвержденным", async () => {
    show({ ...base, approved: true, approved_at: "2026-12-14T09:00:00Z" }, true);
    fireEvent.click(await screen.findByRole("button", { name: "Посмотреть текст" }));
    expect(consentButton().disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "Бриф подтвержден" })).toBeNull();
  });

  it("участник проекта не видит блока согласия", async () => {
    owner.membership_role = "member";
    try {
      show(base);
      fireEvent.click(await screen.findByRole("button", { name: "Посмотреть текст" }));
      expect(screen.getByText("Подтвердить эту версию может владелец проекта.")).toBeTruthy();
      expect(screen.queryByRole("button", { name: CONSENT })).toBeNull();
      expect(screen.queryByText(/закрытый репозиторий GitHub/)).toBeNull();
    } finally {
      owner.membership_role = "owner";
    }
  });

  it("незаполненные обязательные поля названы один раз, без второго предупреждения", async () => {
    show({ ...base, ready: false, missing: ["company", "services"] });
    expect(await screen.findByText(/Чтобы подтвердить бриф, заполните: «.+», «.+»\./)).toBeTruthy();
    expect(document.querySelector(".banner")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Посмотреть текст" }));
    expect(consentButton().disabled).toBe(true);
  });

  it("заявка на удаление: ни раскрытия, ни подтверждения", async () => {
    show({ ...base, deletion_pending: true });
    expect(await screen.findByText(/из-за заявки на удаление данных/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /бриф|текст|Прочитать/ })).toBeNull();
    // блок согласия не просто спрятан под свернутой карточкой: его нет
    expect(screen.queryByText(/закрытый репозиторий GitHub/)).toBeNull();
  });

  it("заявка на удаление: владелец не может подтвердить и на карточке без раскрытия", async () => {
    show({ ...base, deletion_pending: true }, false, undefined, false);
    expect(await screen.findByText(/из-за заявки на удаление данных/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: CONSENT })).toBeNull();
  });

  it("бриф изменился после выгрузки: предупреждение не спрятано под раскрытием", async () => {
    show({ ...base, exported_sha: "old000000000", exported_at: "2026-12-14T09:01:00Z" });
    const banner = await screen.findByText(/статьи пока пишутся по прежним/);
    expect(banner.closest("#brief-preview")).toBeNull();
    expect(screen.getAllByText(/по прежним/)).toHaveLength(1); // сказано один раз
  });

  it("пока перечитываем новую версию, карточка не схлопывается и согласие недоступно", async () => {
    const get = vi.fn().mockResolvedValueOnce(base).mockReturnValueOnce(new Promise(() => {}));
    const { reload, approveBriefPublic } = show(base, false, get);
    fireEvent.click(await screen.findByRole("button", { name: "Прочитать и подтвердить" }));
    reload();
    await waitFor(() => expect(screen.getByText("Обновляем")).toBeTruthy());
    const consent = screen.getByRole("button", { name: CONSENT }) as HTMLButtonElement;
    expect(consent.disabled).toBe(true);
    fireEvent.click(consent);
    expect(approveBriefPublic).not.toHaveBeenCalled();
  });
});
