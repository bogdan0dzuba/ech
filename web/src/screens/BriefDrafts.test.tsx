// Несохраненные правки анкеты не пропадают молча (Issue #694): переход в меню, обновление страницы, истекший сеанс.
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, BriefData, BriefPublic, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { clearBriefDrafts, hasBriefDrafts, loadSectionDraft, pruneBriefDrafts, saveSectionDraft } from "../briefDrafts";
import Brief from "./Brief";

const pub: BriefPublic = {
  text: "# Облачный бриф\n", sha: "abc123def456", full_sha: "a".repeat(64), findings: [], missing: [], ready: true, approved: false,
  approved_at: null, exported_sha: null, exported_at: null, deletion_pending: false, schema_version: 2, path: null,
};
const meOf = (user = "u1", client = "c1"): Me => ({
  user: { id: user, display_name: "Иван", yandex_login: null, email: "i@example.com", yandex_linked: false },
  client: { id: client, name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
});

/** Экран анкеты внутри настоящей сессии: рисуется, когда сессия готова (как за RequireAuth). */
function Gate() {
  const { state } = useSession();
  return state.status === "ready" ? <Brief /> : null;
}

function open(saved: BriefData, opts: { me?: Me; saveBrief?: ReturnType<typeof vi.fn> } = {}) {
  const saveBrief = opts.saveBrief ?? vi.fn().mockImplementation(async (p: BriefData) => ({ data: { ...saved, ...p }, updated_at: "2026-12-16T10:00:00Z" }));
  const api = {
    me: vi.fn().mockResolvedValue(opts.me ?? meOf()),
    getBrief: vi.fn().mockResolvedValue({ data: saved, updated_at: "2026-12-16T09:00:00Z" }),
    getBriefPublic: vi.fn().mockResolvedValue(pub),
    saveBrief,
  } as unknown as Api;
  const view = render(
    <ApiProvider api={api}>
      <SessionProvider>
        <Gate />
      </SessionProvider>
    </ApiProvider>,
  );
  return { ...view, saveBrief };
}
const field = async (label: string) => (await screen.findByLabelText(label)) as HTMLTextAreaElement;
const section = (name: string) => screen.getByRole("region", { name });

beforeEach(() => {
  sessionStorage.clear();
  clearBriefDrafts();
});

describe("анкета: несохраненные правки (Issue #694)", () => {
  it("карточка брифа над анкетой знает о несохраненных правках и не дает подтвердить (Issue #1246)", async () => {
    open({ tone: "Спокойно" });
    fireEvent.click(await screen.findByRole("button", { name: "Проверить и подтвердить бриф" }));
    const consent = screen.getByRole("button", { name: "Подтвердить бриф для ИИ" }) as HTMLButtonElement;
    expect(consent.disabled).toBe(false);
    fireEvent.change(await field("Тон текстов"), { target: { value: "Спокойно, по делу" } });
    await screen.findByText("Есть несохраненные правки. Проверить бриф можно после сохранения.");
    expect(consent.isConnected).toBe(true);
    expect(consent.disabled).toBe(true);
  });

  it("уход с экрана и возврат: введенное на месте, экран говорит, что правки вернули", async () => {
    const first = open({ tone: "Спокойно" });
    fireEvent.change(await field("Опыт компании"), { target: { value: "С 2010 года" } });
    fireEvent.change(await field("Тон текстов"), { target: { value: "Спокойно, по делу" } });
    first.unmount(); // «Обзор» в меню: экран анкеты закрылся

    open({ tone: "Спокойно" });
    expect((await field("Опыт компании")).value).toBe("С 2010 года");
    expect((await field("Тон текстов")).value).toBe("Спокойно, по делу");
    expect(screen.getAllByText(/Вернули правки, которые вы не сохранили/).length).toBe(2);
    expect(screen.getAllByText("Есть несохраненные правки").length).toBe(2);
    const opened = (id: string) => (document.querySelector(`details[data-setting="brief-${id}"]`) as HTMLDetailsElement).open;
    expect([opened("experience"), opened("rules"), opened("channels")]).toEqual([true, true, false]); // вернувшееся не спрятано
  });

  it("правка длиннее 4000 знаков (предел поля 5000, PR #796) возвращается целиком; сохраненное длиннее 4000 не дает ложного «сохранили в другом месте»", async () => {
    const long = "а".repeat(4500);
    const first = open({});
    fireEvent.change(await field("Опыт компании"), { target: { value: long } });
    first.unmount();
    const second = open({});
    expect((await field("Опыт компании")).value).toBe(long);
    second.unmount();

    sessionStorage.clear();
    clearBriefDrafts();
    const saved = { experience: "б".repeat(4500) };
    const third = open(saved);
    fireEvent.change(await field("Опыт компании"), { target: { value: saved.experience + "в" } });
    third.unmount();
    open(saved);
    expect((await field("Опыт компании")).value).toBe(saved.experience + "в");
    expect(screen.queryByText(/сохранили в другом месте/)).toBeNull();
  });

  it("закрытие или обновление вкладки с несохраненными правками: браузер переспрашивает; без правок нет", async () => {
    open({ tone: "Спокойно" });
    await field("Тон текстов");
    const clean = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(clean);
    expect(clean.defaultPrevented).toBe(false);

    fireEvent.change(await field("Тон текстов"), { target: { value: "Иначе" } });
    const dirty = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(dirty);
    expect(dirty.defaultPrevented).toBe(true);
  });

  it("после сохранения раздела правки забыты: при новом открытии нет плашки, на сервер ушло введенное", async () => {
    const first = open({});
    fireEvent.change(await field("Тон текстов"), { target: { value: "Спокойно" } });
    fireEvent.click(section("Тон и правила").querySelector("button.primary") as HTMLButtonElement);
    await waitFor(() => expect(first.saveBrief).toHaveBeenCalled());
    await waitFor(() => expect(loadSectionDraft("u1|c1", "rules")).toBeNull());
    first.unmount();

    open({ tone: "Спокойно" });
    expect((await field("Тон текстов")).value).toBe("Спокойно");
    expect(screen.queryByText(/Вернули правки/)).toBeNull();
  });

  it("«Отменить правки» возвращает сохраненное и забывает введенное", async () => {
    const first = open({ tone: "Спокойно" });
    fireEvent.change(await field("Тон текстов"), { target: { value: "Иначе" } });
    first.unmount();
    open({ tone: "Спокойно" });
    expect((await field("Тон текстов")).value).toBe("Иначе");
    fireEvent.click(screen.getByRole("button", { name: "Отменить правки" }));
    expect((await field("Тон текстов")).value).toBe("Спокойно");
    expect(screen.queryByText(/Вернули правки/)).toBeNull();
    expect(loadSectionDraft("u1|c1", "rules")).toBeNull();
  });

  it("раздел тем временем сохранили в другом месте: правки возвращаются с предупреждением, а не молча", async () => {
    const first = open({ tone: "Было" });
    fireEvent.change(await field("Тон текстов"), { target: { value: "Мое" } });
    first.unmount();
    open({ tone: "Чужое" });
    expect((await field("Тон текстов")).value).toBe("Мое");
    expect(screen.getByText(/сохранили в другом месте/)).toBeTruthy();
  });

  it("ввод во время сохранения раздела не затирается и остается правкой во вкладке (приемка PR 705, С1)", async () => {
    let answer: (b: unknown) => void = () => {};
    const saveBrief = vi.fn().mockImplementation(() => new Promise((r) => (answer = r)));
    open({}, { saveBrief });
    fireEvent.change(await field("Тон текстов"), { target: { value: "А " } });
    fireEvent.change(await field("Факты и ограничения о компании"), { target: { value: "Гарантия 2 года" } });
    fireEvent.click(section("Тон и правила").querySelector("button.primary") as HTMLButtonElement);
    await waitFor(() => expect(saveBrief).toHaveBeenCalledWith(expect.objectContaining({ tone: "А", facts: "Гарантия 2 года" })));
    fireEvent.change(await field("Тон текстов"), { target: { value: "А и Б" } });
    answer({ data: { tone: "А", facts: "Гарантия 2 года" }, updated_at: "2026-12-16T10:00:00Z" });
    await screen.findByText("Есть несохраненные правки");
    expect((await field("Тон текстов")).value).toBe("А и Б");
    expect((await field("Факты и ограничения о компании")).value).toBe("Гарантия 2 года");
    await waitFor(() => expect(loadSectionDraft("u1|c1", "rules")).toEqual({ tone: { base: "А", value: "А и Б" } }));
    expect(screen.queryByText(/сохранили в другом месте/)).toBeNull(); // свое же сохранение не чужое
  });

  it("предупреждение о чужом сохранении держится при каждом открытии, а не одно (приемка PR 705, С2)", async () => {
    const first = open({ tone: "Было" });
    fireEvent.change(await field("Тон текстов"), { target: { value: "Мое" } });
    first.unmount();
    const second = open({ tone: "Чужое" });
    expect(await screen.findByText(/сохранили в другом месте/)).toBeTruthy();
    second.unmount();
    open({ tone: "Чужое" });
    expect((await field("Тон текстов")).value).toBe("Мое");
    expect(await screen.findByText(/сохранили в другом месте/)).toBeTruthy();
    expect(loadSectionDraft("u1|c1", "rules")?.tone.base).toBe("Было");
  });

  it("сохранение соседнего раздела принесло чужую правку этого раздела: предупреждение сразу, база не переезжает (С2)", async () => {
    const saveBrief = vi.fn().mockResolvedValue({ data: { tone: "Чужое", topic: "Котлы" }, updated_at: "2026-12-16T10:00:00Z" });
    open({ tone: "Было" }, { saveBrief });
    fireEvent.change(await field("Тон текстов"), { target: { value: "Мое" } });
    expect(screen.queryByText(/сохранили в другом месте/)).toBeNull();
    fireEvent.change(await field("Тематика"), { target: { value: "Котлы" } });
    fireEvent.click(section("Опыт и источники").querySelector("button.primary") as HTMLButtonElement);
    expect(await screen.findByText(/сохранили в другом месте/)).toBeTruthy();
    expect((await field("Тон текстов")).value).toBe("Мое");
    await waitFor(() => expect(loadSectionDraft("u1|c1", "rules")?.tone).toEqual({ base: "Было", value: "Мое" }));
  });

  it("после сохранения на экране то, что сохранил сервер: нет ложных «несохраненных правок» (Н1, P1)", async () => {
    // сервер, как brief.clean, убирает невидимые знаки (мягкий перенос)
    const saveBrief = vi.fn().mockImplementation(async (p: BriefData) => ({ data: { tone: (p.tone ?? "").replace(/\u00ad/g, "") }, updated_at: "2026-12-16T10:00:00Z" }));
    const first = open({}, { saveBrief });
    fireEvent.change(await field("Тон текстов"), { target: { value: "Спо\u00adкойно" } });
    fireEvent.click(section("Тон и правила").querySelector("button.primary") as HTMLButtonElement);
    await waitFor(() => expect((screen.getByLabelText("Тон текстов") as HTMLTextAreaElement).value).toBe("Спокойно"));
    expect(screen.queryByText("Есть несохраненные правки")).toBeNull();
    await waitFor(() => expect(loadSectionDraft("u1|c1", "rules")).toBeNull());
    const before = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(before);
    expect(before.defaultPrevented).toBe(false);
    first.unmount();
  });

  it("ввод во время сохранения с нормализацией сервера: правка от сохраненного, без ложного «сохранили в другом месте» (Н1, P2)", async () => {
    let answer: (b: unknown) => void = () => {};
    const saveBrief = vi.fn().mockImplementation(() => new Promise((r) => (answer = r)));
    open({}, { saveBrief });
    fireEvent.change(await field("Тон текстов"), { target: { value: "\u00adА" } });
    fireEvent.click(section("Тон и правила").querySelector("button.primary") as HTMLButtonElement);
    await waitFor(() => expect(saveBrief).toHaveBeenCalled());
    fireEvent.change(await field("Тон текстов"), { target: { value: "А и Б" } });
    answer({ data: { tone: "А" }, updated_at: "2026-12-16T10:00:00Z" });
    await waitFor(() => expect(loadSectionDraft("u1|c1", "rules")?.tone.base).toBe("А"));
    expect((await field("Тон текстов")).value).toBe("А и Б");
    expect(screen.queryByText(/сохранили в другом месте/)).toBeNull();
    await waitFor(() => expect(loadSectionDraft("u1|c1", "rules")).toEqual({ tone: { base: "А", value: "А и Б" } }));
  });

  it("чужое сохранение нетронутого поля: поле показывает чужое, правкой не считается, во вкладку не пишется (Н2)", async () => {
    const saveBrief = vi.fn().mockResolvedValue({ data: { tone: "Чужое", topic: "Котлы" }, updated_at: "2026-12-16T10:00:00Z" });
    open({ tone: "Было" }, { saveBrief });
    fireEvent.change(await field("Тематика"), { target: { value: "Котлы" } });
    fireEvent.click(section("Опыт и источники").querySelector("button.primary") as HTMLButtonElement);
    await waitFor(() => expect(saveBrief).toHaveBeenCalled());
    await waitFor(() => expect((screen.getByLabelText("Тон текстов") as HTMLTextAreaElement).value).toBe("Чужое"));
    expect(screen.queryByText("Есть несохраненные правки")).toBeNull();
    expect(screen.queryByText(/Вернули правки/)).toBeNull();
    expect(loadSectionDraft("u1|c1", "rules")).toBeNull();
  });

  it("поле вернули к сохраненному: правка снята, при новом открытии плашки нет (Ж2)", async () => {
    const first = open({ tone: "Было" });
    fireEvent.change(await field("Тон текстов"), { target: { value: "Иначе" } });
    fireEvent.change(await field("Тон текстов"), { target: { value: "Было" } });
    expect(screen.queryByText("Есть несохраненные правки")).toBeNull();
    await waitFor(() => expect(loadSectionDraft("u1|c1", "rules")).toBeNull());
    first.unmount();
    open({ tone: "Было" });
    await field("Тон текстов");
    expect(screen.queryByText(/Вернули правки/)).toBeNull();
  });

  it("контакты (имя, телефон, почта) во вкладке не хранятся (С4)", async () => {
    const first = open({});
    fireEvent.change(await field("Телефон"), { target: { value: "+7 900 000-00-00" } });
    expect(screen.getByText("Есть несохраненные правки")).toBeTruthy();
    expect(loadSectionDraft("u1|c1", "contact")).toBeNull();
    expect(sessionStorage.getItem("echo.brief.drafts.v1") ?? "").not.toContain("900");
    first.unmount();
    open({});
    expect((await field("Телефон")).value).toBe("");
  });

  it("режим поддержки: правки админа во вкладке не хранятся и не восстанавливаются (С3)", async () => {
    saveSectionDraft("u1|c1", "rules", { tone: { base: "", value: "печатал админ" } });
    open({}, { me: { ...meOf("u1", "c1"), support: { reason: "x" } } as unknown as Me });
    expect((await field("Тон текстов")).value).toBe("");
    fireEvent.change(await field("Тон текстов"), { target: { value: "еще" } });
    expect(loadSectionDraft("u1|c1", "rules")?.tone.value).toBe("печатал админ");
  });

  it("правки одного проекта не появляются в другом проекте и у другого человека", async () => {
    const first = open({}, { me: meOf("u1", "c1") });
    fireEvent.change(await field("Тон текстов"), { target: { value: "Проект один" } });
    first.unmount();

    const other = open({}, { me: meOf("u1", "c2") });
    expect((await field("Тон текстов")).value).toBe("");
    other.unmount();

    open({}, { me: meOf("u2", "c1") });
    expect((await field("Тон текстов")).value).toBe("");
    expect(screen.queryByText(/Вернули правки/)).toBeNull();
  });
});

describe("хранилище правок анкеты", () => {
  it("запись старше суток и испорченная запись не возвращаются", () => {
    const now = Date.now();
    saveSectionDraft("u|c", "rules", { tone: { base: "", value: "x" } }, now);
    expect(loadSectionDraft("u|c", "rules", now + 1000)?.tone.value).toBe("x");
    expect(loadSectionDraft("u|c", "rules", now + 25 * 60 * 60 * 1000)).toBeNull();
    sessionStorage.setItem("echo.brief.drafts.v1", JSON.stringify({ "u|c|rules": { at: now, fields: { tone: { base: 1, value: "x" } } } }));
    expect(loadSectionDraft("u|c", "rules", now)).toBeNull();
    sessionStorage.setItem("echo.brief.drafts.v1", "{не json");
    expect(loadSectionDraft("u|c", "rules", now)).toBeNull();
  });

  it("просроченная запись убирается из вкладки при чтении (С5)", () => {
    const now = Date.now();
    saveSectionDraft("u|c", "rules", { tone: { base: "", value: "x" } }, now - 25 * 60 * 60 * 1000);
    expect(hasBriefDrafts(now)).toBe(false);
    expect(sessionStorage.getItem("echo.brief.drafts.v1")).toBeNull();
  });

  it("вошел другой человек: правки прежнего стерты; выход стирает все", () => {
    saveSectionDraft("u1|c", "rules", { tone: { base: "", value: "x" } });
    saveSectionDraft("u2|c", "rules", { tone: { base: "", value: "y" } });
    pruneBriefDrafts("u2");
    expect(loadSectionDraft("u1|c", "rules")).toBeNull();
    expect(loadSectionDraft("u2|c", "rules")?.tone.value).toBe("y");
    expect(hasBriefDrafts()).toBe(true);
    clearBriefDrafts();
    expect(hasBriefDrafts()).toBe(false);
  });
});
