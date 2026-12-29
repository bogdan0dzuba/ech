import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { createMockApi } from "../api/mock";
import { ApiRequestError, type Api, type CompanyConfirmBody, type CompanyDraftOp, type CompanyProfileState, type Me, type MembershipRole } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import CompanyProfileScreen, { canWriteCompany, CompanyStep } from "./CompanyProfile";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}

function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}

type Spy = Api & { patches: { version: number; ops: CompanyDraftOp[] }[]; confirms: CompanyConfirmBody[] };

function setup(kind: string, opts: { wizard?: boolean; scenario?: string; wrap?: (api: Api) => Partial<Api> } = {}) {
  const base = createMockApi(memoryStorage(), `?mock=${opts.scenario ?? "connected"}&mock_login=1&mock_company=${kind}`);
  const patches: Spy["patches"] = [];
  const confirms: CompanyConfirmBody[] = [];
  const api = {
    ...base,
    patchCompanyDraft: (version: number, ops: CompanyDraftOp[]) => {
      patches.push({ version, ops: [...ops] });
      return base.patchCompanyDraft(version, ops);
    },
    confirmCompanyProfile: (body: CompanyConfirmBody) => {
      confirms.push(body);
      return base.confirmCompanyProfile(body);
    },
  } as Api;
  const final = { ...api, ...(opts.wrap ? opts.wrap(api) : {}) } as Api;
  const onNext = vi.fn();
  const onLater = vi.fn();
  render(
    <ApiProvider api={final}>
      <SessionProvider>
        <Ready>
          <MemoryRouter>{opts.wizard ? <CompanyStep onNext={onNext} onLater={onLater} /> : <CompanyProfileScreen />}</MemoryRouter>
        </Ready>
      </SessionProvider>
    </ApiProvider>,
  );
  return { patches, confirms, onNext, onLater, base };
}

const SLOW = { timeout: 4000 };

describe("«О компании»: экран и шаг мастера (решение 935, пакет П3)", () => {
  it("выключатель не включен для клиента: прежняя анкета с разделами", async () => {
    setup("off");
    expect(await screen.findByRole("heading", { name: "О компании", level: 2 }, SLOW)).toBeTruthy();
    expect(await screen.findAllByRole("button", { name: "Сохранить" })).not.toHaveLength(0);
  });

  it("чужой кабинет на просмотр: «только просмотр» и ход изучения не повторяются под полосой кабинета", async () => {
    setup("ready", { wrap: (api) => ({ me: async () => ({ ...(await api.me())!, view_only: true, membership_role: "member" as const }) }) });
    expect((await screen.findAllByText(/Чем занимается компания/, undefined, SLOW)).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Только просмотр/)).toBeNull();
    expect(screen.queryByText(/Прочитали не все страницы|нашли 31 сведение/)).toBeNull();
  });

  it("шаг мастера: тексты раздела 6.1, состояние изучения, одна основная кнопка и «Дополнить позже»", async () => {
    const { onLater } = setup("ready", { wizard: true });
    expect(await screen.findByRole("heading", { name: "Проверьте информацию о вашей компании" })).toBeTruthy();
    expect(screen.getByText(/Мы изучили ваш сайт и подготовили информацию о бизнесе/)).toBeTruthy();
    expect(screen.getByText(/Без вашего подтверждения ничего из этого в статьи не попадет/)).toBeTruthy();
    expect(screen.getByText("Готово: нашли 31 сведение на 14 страницах.")).toBeTruthy();
    expect(document.querySelectorAll(".btn.primary")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Подтвердить и продолжить" })).toBeTruthy();
    // чувствительное развернуто с цитатой, «Дополнительно» свернуто
    expect(screen.getByRole("region", { name: "Цены, цифры и обещания" })).toBeTruthy();
    expect(await screen.findByText("монтаж от 7 500 руб за точку")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Дополнительно/ }).getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByText(/Не просмотрено: Дополнительно/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Дополнить позже" }));
    expect(onLater).toHaveBeenCalled();
  });

  it("ответы нажатиями копятся и уходят одним автосохранением через 800 мс; статус тихий", async () => {
    const { patches } = setup("ready", { wizard: true });
    await screen.findByRole("heading", { name: "Проверьте информацию о вашей компании" });
    await userEvent.click(screen.getByRole("button", { name: "Больше заявок с сайта" }));
    await userEvent.click(screen.getByRole("button", { name: "Не обещать сроки" }));
    expect(screen.getByRole("button", { name: "Больше заявок с сайта" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText("Сохраняем…")).toBeTruthy();
    await screen.findByText("Изменения сохранены", undefined, SLOW);
    expect(patches).toHaveLength(1);
    expect(patches[0]).toEqual({
      version: 3,
      ops: [
        { op: "choose", field: "q_goal", value: "leads" },
        { op: "choose", field: "q_avoid", value: "no_terms" },
      ],
    });
  });

  it("подтверждение: несохраненные правки в том же запросе, seen без свернутого, после раскрытия со свернутым", async () => {
    const { confirms, patches, onNext } = setup("ready", { wizard: true });
    await screen.findByRole("heading", { name: "Проверьте информацию о вашей компании" });
    const list = screen.getByRole("list", { name: "Услуги и товары" });
    await userEvent.click(within(list).getByRole("button", { name: "Изменить: Расчет воздухообмена" }));
    await userEvent.click(within(list).getByRole("button", { name: "Убрать: Расчет воздухообмена" }));
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить и продолжить" }));
    const submit = await screen.findByRole("button", { name: "Подтвердить бриф для ИИ" }, SLOW);
    expect(onNext).not.toHaveBeenCalled();
    expect(screen.getByText(/закрытый репозиторий GitHub/)).toBeTruthy();
    await userEvent.click(submit);
    await waitFor(() => expect(onNext).toHaveBeenCalledTimes(1));
    expect(patches).toHaveLength(0);
    expect(confirms[0].ops).toEqual([{ op: "remove", field: "services", item_id: "i4" }]);
    expect(confirms[0]).toMatchObject({ version: 3, seen_version: 3 });
    expect(confirms[0].seen).toContain("company");
    expect(confirms[0].seen).toContain("q_goal");
    expect(confirms[0].seen).not.toContain("topic");
  });

  it("строка списка короткая: порядок, «убрать», пометка и «Откуда» раскрываются по «Изменить»", async () => {
    setup("ready", { wizard: true });
    await screen.findByRole("heading", { name: "Проверьте информацию о вашей компании" });
    const rows = within(screen.getByRole("list", { name: "Услуги и товары" }));
    expect(rows.queryByRole("button", { name: /^(Убрать|Выше|Ниже)/ })).toBeNull();
    expect(rows.queryByRole("button", { name: "Откуда" })).toBeNull();
    const more = rows.getByRole("button", { name: "Изменить: Расчет воздухообмена" });
    await userEvent.click(more);
    expect(more.getAttribute("aria-expanded")).toBe("true");
    expect(rows.getAllByRole("button", { name: /^(Убрать|Выше|Ниже)/ })).toHaveLength(3);
    expect(rows.getByRole("button", { name: "Откуда" })).toBeTruthy();
    expect(rows.getByText("Предложено системой")).toBeTruthy();
  });

  it("догадку системы видно в свернутой строке", async () => {
    setup("ready", { wizard: true });
    await screen.findByRole("heading", { name: "Проверьте информацию о вашей компании" });
    const row = screen.getByRole("button", { name: "Изменить: Расчет воздухообмена" }).closest("li")!;
    expect(within(row).getByText("предложено")).toBeTruthy();
  });

  it("длинный набор регионов свернут; отмеченный не пропадает после снятия отметки", async () => {
    const towns = (last: boolean) => Array.from({ length: 9 }, (_, n) => ({ id: `t${n}`, label: `Город ${n + 1}`, preselected: last && n === 8 }));
    const withTowns = (s: CompanyProfileState, last: boolean) => ({ ...s, questions: s.questions.map((q) => (q.id === "q_regions" ? { ...q, options: towns(last) } : q)) });
    setup("ready", {
      wizard: true,
      wrap: (api) => ({
        getCompanyProfile: async () => withTowns(await api.getCompanyProfile(), true),
        patchCompanyDraft: async (version: number) => ({ version: version + 1, saved_at: "2026-12-29T10:00:00Z" }),
      }),
    });
    const group = () => within(screen.getAllByRole("group", { name: "Какие регионы важнее всего?" }).at(-1)!);
    await screen.findAllByRole("group", { name: "Какие регионы важнее всего?" }, SLOW);
    expect(group().queryByRole("button", { name: "Город 7" })).toBeNull();
    expect(group().getByRole("button", { name: "Еще 2" })).toBeTruthy();
    await userEvent.click(group().getByRole("button", { name: "Город 9" }));
    await waitFor(() => expect(group().getByRole("button", { name: "Город 9" }).getAttribute("aria-pressed")).toBe("false"), SLOW);
    await userEvent.click(group().getByRole("button", { name: "Еще 2" }));
    expect(group().getByRole("button", { name: "Город 7" })).toBeTruthy();
  });

  it("раскрытое «Дополнительно» входит в подтверждение", async () => {
    const { confirms } = setup("ready");
    await screen.findByRole("button", { name: "Подтвердить изменения" });
    await userEvent.click(screen.getByRole("button", { name: /Дополнительно/ }));
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить изменения" }));
    await waitFor(() => expect(confirms).toHaveLength(1));
    expect(confirms[0].seen).toContain("topic");
    expect(await screen.findByText(/^Сведения о компании подтверждены\./)).toBeTruthy();
  });

  const waiting = {
    text: "# Бриф", sha: "abc123def456", full_sha: "a".repeat(64), findings: [], missing: [], ready: true, approved: false,
    approved_at: null, exported_sha: null, exported_at: null, deletion_pending: false, schema_version: 2, path: null,
  };
  it("«Дополнительно» не смотрели, бриф ждет: итог зовет к брифу кнопкой; бриф подтвержден: шага уже нет", async () => {
    setup("ready", { wrap: () => ({ getBriefPublic: vi.fn().mockResolvedValue(waiting), approveBriefPublic: vi.fn().mockResolvedValue({ ...waiting, approved: true }) }) });
    await userEvent.click(await screen.findByRole("button", { name: "Подтвердить изменения" }));
    const go = await screen.findByRole("button", { name: "Перейти к брифу" }, SLOW);
    expect(go.closest(".banner")!.textContent).toMatch(/^Подтверждено\. Не просмотрено: Дополнительно\. Остался один шаг: прочитайте бриф для ИИ-автора и подтвердите его\./);
    await waitFor(() => expect(document.activeElement?.className).toBe("cp-foot")); // фокус на итог ставит следующий кадр: нажать раньше, он уведет фокус с брифа
    await userEvent.click(go);
    expect(document.activeElement?.id).toBe("company-brief");
    await userEvent.click(screen.getByRole("button", { name: "Прочитать и подтвердить" }));
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить бриф для ИИ" }));
    await waitFor(() => expect(screen.queryByText(/Остался один шаг/)).toBeNull());
  });

  it("новая правка после подтверждения: прежний итог и зов к брифу убраны", async () => {
    setup("ready", { wrap: () => ({ getBriefPublic: vi.fn().mockResolvedValue(waiting) }) });
    await userEvent.click(await screen.findByRole("button", { name: "Подтвердить изменения" }));
    await screen.findByRole("button", { name: "Перейти к брифу" }, SLOW);
    const rows = within(screen.getByRole("list", { name: "Услуги и товары" }));
    await userEvent.click(rows.getByRole("button", { name: "Изменить: Расчет воздухообмена" }));
    await userEvent.click(rows.getByRole("button", { name: "Убрать: Расчет воздухообмена" }));
    await screen.findByText("Изменения сохранены", undefined, SLOW);
    expect(screen.queryByRole("button", { name: "Перейти к брифу" })).toBeNull();
  });

  it("сотрудник без права согласия: бриф подтвердит владелец, себя он в этой фразе не видит", async () => {
    setup("ready", { wrap: (api) => ({ me: async () => ({ ...(await api.me())!, membership_role: "member" as MembershipRole }), getBriefPublic: vi.fn().mockResolvedValue({ ...waiting, ready: false, missing: ["services"] }) }) });
    expect(await screen.findByText(/После этого бриф подтвердит владелец проекта\.$/)).toBeTruthy();
  });

  it("проверка сайта закончилась: «Начали проверку» уходит, остается итог", async () => {
    let done = false, refreshed = false;
    setup("ready", { wrap: (api) => ({
      refreshCompanyProfile: vi.fn().mockResolvedValue({ status: "started" }),
      getCompanyProfile: async () => {
        const s = await api.getCompanyProfile();
        return refreshed && !done ? { ...s, analysis: { ...s.analysis, status: "running" as const } } : s;
      },
    }) });
    await screen.findByText(/^Готово: нашли/);
    refreshed = true;
    await userEvent.click(screen.getByRole("button", { name: "Заполнить с сайта" }));
    expect(await screen.findByText(/^Начали проверку сайта/)).toBeTruthy();
    done = true;
    await waitFor(() => expect(screen.queryByText(/^Начали проверку сайта/)).toBeNull(), { timeout: 9000 });
    expect(screen.getByText(/^Готово: нашли/)).toBeTruthy();
  }, 12000);

  it("бриф еще не готов: последним шагом его не называем", async () => {
    setup("ready", { wrap: () => ({ getBriefPublic: vi.fn().mockResolvedValue({ ...waiting, ready: false, missing: ["services"] }) }) });
    await userEvent.click(await screen.findByRole("button", { name: "Подтвердить изменения" }));
    expect(await screen.findByText(/^Подтверждено\./, undefined, SLOW)).toBeTruthy();
    expect(screen.queryByText(/Остался один шаг/)).toBeNull();
  });

  it("сведения уже нашли на сайте: карточка брифа просит проверить их, а не заполнить", async () => {
    setup("ready", { wrap: () => ({ getBriefPublic: vi.fn().mockResolvedValue({ ...waiting, ready: false, missing: ["company", "services"] }) }) });
    expect(await screen.findByText(/^Сначала проверьте сведения ниже и нажмите «Подтвердить изменения»/)).toBeTruthy();
    expect(screen.queryByText(/заполните/)).toBeNull();
  });

  it("409 у автосохранения: черновик перечитан, свои операции наложены и отправлены снова, клиент конфликта не видит", async () => {
    let first = true;
    const { patches, base } = setup("ready", {
      wizard: true,
      wrap: (api) => ({
        patchCompanyDraft: async (v: number, ops: CompanyDraftOp[]) => {
          if (first) {
            first = false;
            // фоновое наложение фактов подняло версию черновика
            await base.patchCompanyDraft(3, []);
            await api.patchCompanyDraft(v, ops).catch(() => undefined);
            throw new ApiRequestError("version_conflict", 409);
          }
          return api.patchCompanyDraft(v, ops);
        },
      }),
    });
    await screen.findByRole("heading", { name: "Проверьте информацию о вашей компании" });
    await userEvent.click(screen.getByRole("button", { name: "Узнаваемость компании" }));
    await screen.findByText("Изменения сохранены", undefined, SLOW);
    expect(patches.at(-1)).toEqual({ version: 4, ops: [{ op: "choose", field: "q_goal", value: "brand" }] });
    expect(screen.getByRole("button", { name: "Узнаваемость компании" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.queryByText(/С сайта пришли новые сведения/)).toBeNull();
  });

  it("409 у подтверждения не повторяется: «С сайта пришли новые сведения: проверьте», новое подсвечено", async () => {
    let calls = 0;
    setup("ready", {
      wizard: true,
      wrap: () => ({
        confirmCompanyProfile: async () => {
          calls += 1;
          throw new ApiRequestError("version_conflict", 409, { new_items: ["i4"] });
        },
      }),
    });
    await screen.findByRole("heading", { name: "Проверьте информацию о вашей компании" });
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить и продолжить" }));
    expect(await screen.findByText(/С сайта пришли новые сведения: проверьте/)).toBeTruthy();
    expect(calls).toBe(1);
    expect(screen.getAllByText("Новое")).toHaveLength(1);
  });

  it("field_changed: оба значения, «Оставить мое» шлет rebase и повторяет подтверждение", async () => {
    let n = 0;
    const { patches } = setup("ready", {
      wizard: true,
      wrap: (api) => ({
        confirmCompanyProfile: async (b: CompanyConfirmBody) => {
          n += 1;
          if (n === 1) throw new ApiRequestError("field_changed", 409, { field: "company", brief_value: "Старое описание", draft_value: "Новое описание" });
          return api.confirmCompanyProfile(b);
        },
      }),
    });
    await screen.findByRole("heading", { name: "Проверьте информацию о вашей компании" });
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить и продолжить" }));
    expect(await screen.findByText(/Поле «Чем занимается компания» изменили в другом месте/)).toBeTruthy();
    expect(screen.getByText("Старое описание")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Оставить мое" }));
    await waitFor(() => expect(n).toBe(2));
    expect(patches[0].ops).toEqual([{ op: "rebase", field: "company", keep: "draft" }]);
  });

  it("противоречие цен решается нажатием, без ввода текста", async () => {
    const { patches } = setup("price_conflict", { wizard: true });
    expect(await screen.findByText("На сайте разные цены. Какую использовать?")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Не писать цену" }));
    await screen.findByText("Изменения сохранены", undefined, SLOW);
    expect(patches[0].ops).toEqual([{ op: "resolve", field: "price_note", item_id: "i7", value: "none" }]);
  });

  it("настройки показывают автозаполнение и бриф до основной анкеты", async () => {
    setup("ready");
    expect(await screen.findByRole("button", { name: "Заполнить с сайта" })).toBeTruthy();
    const brief = await screen.findByRole("heading", { name: "Бриф для ИИ-автора" });
    const main = screen.getByRole("heading", { name: "Главное" });
    expect(brief.compareDocumentPosition(main) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const open = screen.getByRole("button", { name: /^(Прочитать и подтвердить|Посмотреть текст)$/ });
    expect(open.getAttribute("aria-expanded")).toBe("false");
    await userEvent.click(open);
    expect(open.getAttribute("aria-expanded")).toBe("true");
  });

  it("настройки: при несохраненных правках карточка брифа не дает подтвердить и не теряет блок согласия", async () => {
    const approveBriefPublic = vi.fn();
    const brief = {
      text: "# Бриф", sha: "abc123def456", full_sha: "a".repeat(64), findings: [], missing: [], ready: true, approved: false,
      approved_at: null, exported_sha: null, exported_at: null, deletion_pending: false, schema_version: 2, path: null,
    };
    setup("ready", { wrap: () => ({ getBriefPublic: vi.fn().mockResolvedValue(brief), approveBriefPublic }) });
    await userEvent.click(await screen.findByRole("button", { name: "Прочитать и подтвердить" }));
    const consent = screen.getByRole("button", { name: "Подтвердить бриф для ИИ" }) as HTMLButtonElement;
    expect(consent.disabled).toBe(false);
    const list = screen.getByRole("list", { name: "Услуги и товары" });
    await userEvent.click(within(list).getByRole("button", { name: "Изменить: Расчет воздухообмена" }));
    await userEvent.click(within(list).getByRole("button", { name: "Убрать: Расчет воздухообмена" }));
    expect(screen.getByText("Есть несохраненные правки. Проверить бриф можно после сохранения.")).toBeTruthy();
    expect(consent.isConnected).toBe(true);
    expect(consent.disabled).toBe(true);
    expect(approveBriefPublic).not.toHaveBeenCalled();
  });

  it("пока согласие на бриф отправляется, «Подтвердить изменения» недоступна", async () => {
    const approveBriefPublic = vi.fn().mockReturnValue(new Promise(() => {}));
    const brief = {
      text: "# Бриф", sha: "abc123def456", full_sha: "a".repeat(64), findings: [], missing: [], ready: true, approved: false,
      approved_at: null, exported_sha: null, exported_at: null, deletion_pending: false, schema_version: 2, path: null,
    };
    setup("ready", { wrap: () => ({ getBriefPublic: vi.fn().mockResolvedValue(brief), approveBriefPublic }) });
    const confirm = (await screen.findByRole("button", { name: "Подтвердить изменения" })) as HTMLButtonElement;
    await userEvent.click(await screen.findByRole("button", { name: "Прочитать и подтвердить" }));
    expect(confirm.disabled).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить бриф для ИИ" }));
    expect(confirm.disabled).toBe(true);
  });

  it("наблюдатель не запускает заполнение с сайта", async () => {
    setup("ready", { wrap: (api) => ({ me: async () => ({ ...(await api.me())!, membership_role: "observer" as MembershipRole }) }) });
    expect(await screen.findByRole("heading", { name: "Бриф для ИИ-автора" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Заполнить с сайта" })).toBeNull();
  });

  it("противоречие цен: у каждого варианта видно само значение", async () => {
    setup("price_conflict", { wizard: true });
    expect(await screen.findByText("Вариант 1 · 7 500 руб за точку")).toBeTruthy();
    expect(screen.getByText("Вариант 2 · 8 000 руб за точку")).toBeTruthy();
  });

  it("настройки: «Подтвердить изменения» неактивна без изменений, предложения с сайта принимаются", async () => {
    setup("changes");
    // все подтверждено: вместо формы сводка, подтверждать нечего
    const edit = await screen.findByRole("button", { name: "Изменить сведения" });
    expect(document.querySelector('[data-setting="company-services"]')!.textContent).toContain("Монтаж приточной вентиляции");
    expect(screen.queryByRole("button", { name: "Подтвердить изменения" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Главное" })).toBeNull();
    await userEvent.click(edit);
    const btn = await screen.findByRole("button", { name: "Подтвердить изменения" });
    expect((btn as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/На сайте нашли изменения: 2/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Посмотреть" }));
    await userEvent.click(await screen.findByRole("button", { name: "Принять: Шумоглушение вентиляции" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Принять: Шумоглушение вентиляции" })).toBeNull());
    expect(screen.getByRole("button", { name: "Принять: Монтаж от 8 000 руб за точку" })).toBeTruthy();
  });

  it("устаревшее предложение (409 change_stale, решение 967): текст словами, список перечитан", async () => {
    let gets = 0;
    setup("changes", {
      wrap: (api) => ({
        decideCompanyChanges: async () => {
          throw new ApiRequestError("change_stale", 409);
        },
        getCompanyChanges: async () => {
          gets += 1;
          return api.getCompanyChanges();
        },
      }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Посмотреть" }, SLOW));
    await userEvent.click(await screen.findByRole("button", { name: "Принять: Шумоглушение вентиляции" }));
    expect(await screen.findByText("Это предложение устарело: значение уже изменили. Список обновлен.")).toBeTruthy();
    await waitFor(() => expect(gets).toBe(2));
  });

  it("карточка ушла после автосохранения (основание устарело, решение 967): список и число перечитаны", async () => {
    let saved = false;
    setup("changes", {
      wrap: (api) => ({
        patchCompanyDraft: async (v, ops) => {
          saved = true;
          return api.patchCompanyDraft(v, ops);
        },
        getCompanyChanges: async () => {
          const l = await api.getCompanyChanges();
          return saved ? l.filter((c) => c.id !== "c1") : l;
        },
        getCompanyProfile: async () => {
          const s = await api.getCompanyProfile();
          return saved ? { ...s, changes_pending: 1 } : s;
        },
      }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Посмотреть" }, SLOW));
    expect(await screen.findByRole("button", { name: "Принять: Шумоглушение вентиляции" })).toBeTruthy();
    await userEvent.click(await screen.findByRole("button", { name: "Изменить сведения" }));
    await userEvent.click(screen.getByRole("button", { name: "Узнаваемость компании" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Принять: Шумоглушение вентиляции" })).toBeNull(), SLOW);
    expect(screen.getByRole("button", { name: "Принять: Монтаж от 8 000 руб за точку" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Свернуть" }));
    expect(await screen.findByText(/На сайте нашли изменения: 1/)).toBeTruthy();
  });

  it("сайт недоступен: причина словами, вопросы работают, «Сайт не прочитан» с «Дополнить»", async () => {
    setup("unavailable", { wizard: true });
    expect(await screen.findByText("Сайт не открылся: сайт не отвечает. Ответьте на вопросы: заполнить анкету можно и без сайта.")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Дополнить" }).length).toBeGreaterThanOrEqual(3);
    expect(screen.getAllByText("Сайт не прочитан").length).toBeGreaterThanOrEqual(3);
    expect(screen.queryByText("Не нашли на сайте")).toBeNull();
    expect(screen.getByRole("button", { name: "Больше звонков" })).toBeTruthy();
  });

  it("режим поддержки: только просмотр, кнопок записи нет, изучение не запускается", async () => {
    const start = vi.fn();
    setup("ready", { wrap: (api) => ({ me: async () => {
        const m = await api.me();
        return m ? { ...m, support: { expires_at: "2026-12-19T00:00:00Z" } } : m;
      }, startCompanyProfile: start }) });
    expect(await screen.findByText(/Только просмотр/, undefined, SLOW)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Подтвердить изменения" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Убрать/ })).toBeNull();
    expect(start).not.toHaveBeenCalled();
  });

  it("поддержка видит сводку и раскрывает длинное, но не меняет сведения", async () => {
    setup("changes", { wrap: (api) => ({ me: async () => ({ ...(await api.me())!, support: { expires_at: "2026-12-19T00:00:00Z" } }) }) });
    await waitFor(() => expect(document.querySelector('[data-setting="company-company"]')).toBeTruthy(), SLOW);
    // длинное читается целиком в раскрытой строке, короткое второй раз не повторяем
    for (const row of document.querySelectorAll('[data-setting^="company-"]')) {
      const value = row.querySelector(".set-value")?.textContent ?? "";
      const long = value.length > 60;
      expect(row.querySelector("p.small")?.textContent ?? "").toBe(long ? value : "");
      expect(Boolean(row.querySelector(".set-clip"))).toBe(long); // обрезано только то, что раскрывается
    }
    expect(screen.queryByRole("button", { name: "Изменить сведения" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Подтвердить изменения" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Убрать/ })).toBeNull();
  });

  it("мастер показывает форму, даже когда все подтверждено", async () => {
    setup("changes", { wizard: true });
    expect(await screen.findByRole("heading", { name: "Главное" }, SLOW)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Изменить сведения" })).toBeNull();
  });

  it("сводка: сбой изучения сайта не спрятан, обычное «изучили» не занимает место", async () => {
    setup("changes", { wrap: (api) => ({ getCompanyProfile: async () => {
        const [s, failed] = [await api.getCompanyProfile(), await createMockApi(memoryStorage(), "?mock=connected&mock_login=1&mock_company=unavailable").getCompanyProfile()];
        return { ...s!, analysis: failed!.analysis } as Awaited<ReturnType<Api["getCompanyProfile"]>>;
      } }) });
    expect(await screen.findByRole("button", { name: "Изменить сведения" }, SLOW)).toBeTruthy();
    expect(screen.getByText(/Сайт не открылся/)).toBeTruthy();
  });

  it.each([
    ["ждет подтверждения", { needs_confirm: true }],
    ["пустое обязательное поле", { required_missing: ["company"] }],
  ])("%s: сразу форма, а не сводка", async (_, over) => {
    setup("changes", { wrap: (api) => ({ getCompanyProfile: async () => ({ ...(await api.getCompanyProfile()), ...over }) as Awaited<ReturnType<Api["getCompanyProfile"]>> }) });
    expect(await screen.findByRole("heading", { name: "Главное" }, SLOW)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Изменить сведения" })).toBeNull();
  });
});

// Совпадение COMPANY_EDITOR_ROLES с EDITOR_ROLES сервера сверяет app/tests/test_company_profile_scaffold.py.
describe("«О компании»: право записи по роли (решение 890)", () => {
  const base = { support: null } as unknown as Me;
  it("пишут роли из списка, поддержка нет", () => {
    expect(canWriteCompany({ ...base, membership_role: "owner" })).toBe(true);
    expect(canWriteCompany({ ...base, membership_role: "member" })).toBe(true);
    expect(canWriteCompany({ ...base, membership_role: "owner", support: { expires_at: "2026-12-19T00:00:00Z" } } as Me)).toBe(false);
    expect(canWriteCompany({ ...base, membership_role: "observer" as MembershipRole })).toBe(false);
  });
});
