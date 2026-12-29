// Синхронизация «О компании» с сервером (решение 935, раздел 8.3а, пакет П3): гонки опроса и сохранения, смена проекта,
// отказы 501 и 422, уход со страницы, двойное подтверждение. Случаи П1-П7 пришли из приемки «сломай» PR 977.
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectedAccount, setExpectedAccount } from "../api/account";
import { ApiProvider } from "../api/context";
import { onLeftUnsaved } from "../api/events";
import { createMockApi } from "../api/mock";
import { activeProject, setActiveProject } from "../api/project";
import { ApiRequestError, type Api, type CompanyConfirmBody, type CompanyDraftOp, type CompanyItem, type CompanyProfileState } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { applyOps, fitSingle, SINGLE_FIELDS } from "../companyForm";
import CompanyProfileScreen, { CompanyStep } from "./CompanyProfile";
import { SAVE_DELAY_MS, split422, useCompanyDraft } from "./companyProfile/useCompanyDraft";
import { resetCompanyOnCache, useCompanyOn } from "./companyProfile/useCompanyOn";
import Layout from "./Layout";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}
function Ready({ children }: { children: ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}
const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x));
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

type Log = { op: string; project: string | null; version?: number; ops?: CompanyDraftOp[]; body?: CompanyConfirmBody };

/** Сервер-подделка: черновик с версией, PATCH накладывает операции, GET отдает снимок на момент вызова. */
async function fakeServer(kind: string, over: (s: CompanyProfileState) => CompanyProfileState = (s) => s) {
  const base = createMockApi(memoryStorage(), `?mock=connected&mock_login=1&mock_company=${kind}`);
  let state: CompanyProfileState = over(clone(await base.getCompanyProfile()));
  const log: Log[] = [];
  let holdGet: null | ((snap: CompanyProfileState) => Promise<CompanyProfileState>) = null;
  let patchImpl: null | ((v: number, ops: CompanyDraftOp[]) => Promise<{ version: number; saved_at: string }>) = null;
  let confirmImpl: null | ((b: CompanyConfirmBody) => Promise<unknown>) = null;
  /** Второе значение поля, где допустимо одно, сервер не принимает (company_draft.apply_ops). */
  const single = (ops: CompanyDraftOp[]) => {
    let s = state;
    for (const o of ops) {
      const items = s.fields.find((f) => f.id === o.field)?.items ?? [];
      if (SINGLE_FIELDS.includes(o.field) && (o.op === "add" || o.op === "set_text") && items.length && !items.some((i) => i.id === o.item_id)) throw new ApiRequestError("bad_value", 422, { field: o.field });
      s = applyOps(s, [o]);
    }
  };
  const doPatch = (v: number, ops: CompanyDraftOp[]) => {
    if (v !== state.version) throw new ApiRequestError("version_conflict", 409);
    single(ops);
    state = { ...applyOps(state, ops), version: state.version + 1 };
    return { version: state.version, saved_at: new Date().toISOString() };
  };
  const api = {
    ...base,
    getCompanyProfile: async () => {
      const snap = clone(state);
      log.push({ op: "get", project: activeProject() });
      if (holdGet) {
        const h = holdGet;
        holdGet = null;
        return h(snap);
      }
      return snap;
    },
    startCompanyProfile: async () => {
      log.push({ op: "start", project: activeProject() });
      return { status: "running" };
    },
    patchCompanyDraft: async (v: number, ops: CompanyDraftOp[]) => {
      log.push({ op: "patch", project: activeProject(), version: v, ops: clone(ops) });
      return patchImpl ? patchImpl(v, ops) : doPatch(v, ops);
    },
    confirmCompanyProfile: async (b: CompanyConfirmBody) => {
      log.push({ op: "confirm", project: activeProject(), body: clone(b) });
      if (confirmImpl) return confirmImpl(b);
      if (b.version !== state.version) throw new ApiRequestError("version_conflict", 409);
      single(b.ops);
      state = { ...applyOps(state, b.ops), version: state.version + 1, confirmed_at: new Date().toISOString(), needs_confirm: false };
      return { confirmed_at: state.confirmed_at, fields: b.seen, left: [], unseen: [] };
    },
  } as Api;
  return {
    api,
    log,
    get state() {
      return state;
    },
    /** Сайт дочитан: в черновике появилось описание компании, версия выросла. */
    siteText(text: string) {
      const item = { id: "i-site", text, status: "found", origin: "site", sensitive: false, sources: [], conflict: null } as CompanyItem;
      state = { ...state, version: state.version + 1, analysis: { ...state.analysis, status: "done" }, fields: state.fields.map((f) => (f.id === "company" ? { ...f, items: [item] } : f)) };
    },
    patches: () => log.filter((l) => l.op === "patch"),
    hold(fn: (snap: CompanyProfileState) => Promise<CompanyProfileState>) {
      holdGet = fn;
    },
    setPatch(fn: typeof patchImpl) {
      patchImpl = fn;
    },
    setConfirm(fn: typeof confirmImpl) {
      confirmImpl = fn;
    },
    doPatch,
  };
}
function mount(api: Api) {
  return render(
    <ApiProvider api={api}>
      <SessionProvider>
        <Ready>
          <MemoryRouter>
            <CompanyProfileScreen />
          </MemoryRouter>
        </Ready>
      </SessionProvider>
    </ApiProvider>,
  );
}
/** Чьи правки кабинет назвал несохраненными (плашка Layout, Issue #1269). */
let leftOff: () => void = () => undefined;
function watchLeft(): string[] {
  const seen: string[] = [];
  leftOff = onLeftUnsaved((client) => void seen.push(client));
  return seen;
}
afterEach(() => leftOff());

// Управляем только временем таймеров. Асинхронные ответы и React остаются в act.
async function advance(ms: number) {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
}

async function until<T>(check: () => T): Promise<T> {
  const timeout = 6000;
  for (let elapsed = 0; ; elapsed += 100) {
    await advance(0);
    try {
      return check();
    } catch (error) {
      if (elapsed >= timeout) throw error;
    }
    await advance(100);
  }
}

// При таймауте Vitest завершает тест до его finally. Часы восстанавливает только afterEach.
let generation = 0;
async function restoreClock() {
  if (!vi.isFakeTimers()) return;
  try {
    await act(async () => { cleanup(); });
    vi.clearAllTimers();
  } finally {
    vi.useRealTimers();
    setActiveProject(null);
  }
}
afterEach(async () => {
  generation++;
  await restoreClock();
});

function clockIt(
  name: string,
  run: (srv: Awaited<ReturnType<typeof fakeServer>>) => Promise<void>,
  timeout?: number,
  kind = "ready",
) {
  it(name, async () => {
    const own = ++generation;
    // Подготовка поддельного сервера использует реальные задержки.
    const srv = await fakeServer(kind);
    if (own !== generation) return;
    vi.useFakeTimers();
    await run(srv);
  }, timeout);
}

async function clickWithClock(element: HTMLElement) {
  const user = userEvent.setup({ advanceTimers: (ms) => vi.advanceTimersByTime(ms) });
  let settled = false;
  const click = user.click(element);
  void click.then(() => { settled = true; }, () => { settled = true; });
  // RTL завершает асинхронную обертку собственным таймером с нулевой задержкой.
  for (let i = 0; i < 100 && !settled; i++) await advance(0);
  if (!settled) throw new Error("Клик не завершился при продвижении часов");
  await click;
}

const SLOW = { timeout: 6000 };
const box = () => screen.getByLabelText("Чем занимается компания") as HTMLTextAreaElement;
const companyText = (s: CompanyProfileState) => s.fields.find((f) => f.id === "company")!.items[0].text;

describe("«О компании»: синхронизация с сервером", () => {
  clockIt("П1 ответ опроса, ушедший до сохранения, не откатывает сохраненный ввод", async (srv) => {
    mount(srv.api);
    await until(() => screen.getByLabelText("Чем занимается компания"));
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    srv.hold(async (snap) => {
      await gate;
      return snap;
    });
    await until(() => expect(srv.log.filter((l) => l.op === "get").length).toBeGreaterThanOrEqual(2));
    fireEvent.change(box(), { target: { value: "Вентиляция складов, 15 лет" } });
    await until(() => screen.getByText("Изменения сохранены"));
    await act(async () => {
      release();
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(box().value).toBe("Вентиляция складов, 15 лет");
    fireEvent.change(box(), { target: { value: box().value + "!" } });
    await until(() => expect(companyText(srv.state)).toBe("Вентиляция складов, 15 лет!"));
    expect(srv.patches().every((p) => p.version !== undefined)).toBe(true);
  }, 20000, "researching");

  it("П2 смена проекта: несохраненные правки не уходят с заголовком другого проекта", async () => {
    const srv = await fakeServer("ready");
    const r = mount(srv.api);
    await screen.findByLabelText("Чем занимается компания", undefined, SLOW);
    const left = watchLeft();
    const own = activeProject();
    await userEvent.click(screen.getByRole("button", { name: "Больше заявок с сайта" }));
    setActiveProject("project-B");
    r.unmount();
    await sleep(50);
    expect(left).toEqual([own]); // правка не ушла никуда: человек об этом узнает
    expect(srv.log.filter((l) => l.op === "patch" && l.project === "project-B")).toHaveLength(0);
    setActiveProject(null);
  });

  it("смена проекта через сессию: правки сначала уходят в прежний проект", async () => {
    const srv = await fakeServer("ready");
    const api = { ...srv.api, selectProject: async () => undefined } as unknown as Api;
    let switchTo!: (id: string) => Promise<unknown>;
    function Grab() {
      switchTo = useSession().switchProject;
      return null;
    }
    render(
      <ApiProvider api={api}>
        <SessionProvider>
          <Ready>
            <MemoryRouter>
              <Grab />
              <CompanyProfileScreen />
            </MemoryRouter>
          </Ready>
        </SessionProvider>
      </ApiProvider>,
    );
    await screen.findByLabelText("Чем занимается компания", undefined, SLOW);
    const before = activeProject();
    const left = watchLeft();
    await userEvent.click(screen.getByRole("button", { name: "Больше заявок с сайта" }));
    await act(async () => {
      await switchTo("project-B").catch(() => undefined);
    });
    const p = srv.patches();
    expect(p.length).toBeGreaterThanOrEqual(1);
    expect(p[0].project).toBe(before);
    expect(p.filter((x) => x.project === "project-B")).toHaveLength(0);
    expect(left).toEqual([]); // все сохранилось: предупреждать не о чем
    setActiveProject(null);
  });

  it("смена проекта: правка, введенная до ответа /api/me нового проекта, уходит в прежний (Issue #623)", async () => {
    const srv = await fakeServer("ready");
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const me = vi.fn(async (project?: string) => {
      const m = (await srv.api.me())!;
      if (!project) return m;
      await gate;
      return { ...m, client: { ...m.client, id: project } };
    });
    const api = { ...srv.api, me, selectProject: async () => undefined } as unknown as Api;
    let switchTo!: (id: string) => Promise<unknown>;
    function Grab() {
      switchTo = useSession().switchProject;
      return null;
    }
    render(
      <ApiProvider api={api}>
        <SessionProvider>
          <Ready>
            <MemoryRouter>
              <Grab />
              <CompanyProfileScreen />
            </MemoryRouter>
          </Ready>
        </SessionProvider>
      </ApiProvider>,
    );
    await screen.findByLabelText("Чем занимается компания", undefined, SLOW);
    const before = activeProject();
    let done!: Promise<unknown>;
    act(() => {
      done = switchTo("project-B");
    });
    await waitFor(() => expect(me).toHaveBeenLastCalledWith("project-B"));
    await userEvent.click(screen.getByRole("button", { name: "Больше заявок с сайта" }));
    expect(activeProject()).toBe(before);
    await act(async () => {
      release();
      await done;
    });
    expect(srv.patches().length).toBeGreaterThanOrEqual(1);
    expect(srv.patches().every((p) => p.project === before)).toBe(true);
    expect(activeProject()).toBe("project-B");
    setActiveProject(null);
  });

  clockIt("П3 501: ввод остается на экране, повторов нет, следующая правка тоже не шлется", async (srv) => {
    srv.setPatch(async () => {
      throw new ApiRequestError("not_implemented", 501);
    });
    mount(srv.api);
    await until(() => screen.getByLabelText("Чем занимается компания"));
    fireEvent.change(box(), { target: { value: "Мой текст о компании" } });
    await until(() => screen.getByText(/Изменения на экране не потеряются/));
    await advance(2500);
    expect(box().value).toBe("Мой текст о компании");
    expect(srv.patches()).toHaveLength(1);
    fireEvent.change(box(), { target: { value: "Мой текст о компании." } });
    await advance(1200);
    expect(srv.patches()).toHaveLength(1);
    expect(screen.getByText(/Изменения на экране не потеряются/)).toBeTruthy();
  }, 15000);

  it("П4 422 у длинного текста (без поля в ответе): ввод остается, текст называет поле и предел, исправление уходит одной операцией", async () => {
    const srv = await fakeServer("ready");
    srv.setPatch(async (v, ops) => {
      if (ops.some((o) => (o.value ?? "").length > 5000)) throw new ApiRequestError("http_422", 422);
      return srv.doPatch(v, ops);
    });
    mount(srv.api);
    await screen.findByLabelText("Чем занимается компания", undefined, SLOW);
    expect(box().maxLength).toBe(5000);
    const long = "Описание ".repeat(800);
    fireEvent.change(box(), { target: { value: long } });
    expect(await screen.findByText(/Поле «Чем занимается компания»: слишком длинный текст, можно не больше 5000 знаков/, undefined, SLOW)).toBeTruthy();
    expect(box().value.length).toBe(long.length);
    fireEvent.change(box(), { target: { value: "Коротко о компании" } });
    await waitFor(() => expect(companyText(srv.state)).toBe("Коротко о компании"), SLOW);
    const last = srv.patches().at(-1)!;
    expect(last.ops!.filter((o) => o.op === "set_text" && o.field === "company")).toHaveLength(1);
  }, 15000);

  it("П5 уход со страницы во время сохранения: правки, сделанные за это время, тоже уходят", async () => {
    const srv = await fakeServer("ready");
    let release!: () => void;
    let first = true;
    srv.setPatch(async (v, ops) => {
      if (first) {
        first = false;
        await new Promise<void>((r) => (release = r));
      }
      return srv.doPatch(v, ops);
    });
    const r = mount(srv.api);
    await screen.findByLabelText("Чем занимается компания", undefined, SLOW);
    await userEvent.click(screen.getByRole("button", { name: "Больше заявок с сайта" }));
    await waitFor(() => expect(srv.patches()).toHaveLength(1), SLOW);
    await userEvent.click(screen.getByRole("button", { name: "Не обещать сроки" }));
    r.unmount();
    release();
    await sleep(300);
    expect(srv.patches().flatMap((l) => l.ops!).some((o) => o.op === "choose" && (o.value ?? "").split(",").includes("no_terms"))).toBe(true);
  });

  it("П6 сбой GET /api/company-profile (не feature_off): прежняя анкета и кнопка «Повторить»", async () => {
    const srv = await fakeServer("ready");
    const api = {
      ...srv.api,
      getCompanyProfile: async () => {
        throw new ApiRequestError("http_500", 500);
      },
    } as Api;
    mount(api);
    expect(await screen.findByText(/Сведения о компании открыты анкетой/, undefined, SLOW)).toBeTruthy();
    await waitFor(() => expect(screen.queryAllByRole("button", { name: "Сохранить" }).length).toBeGreaterThan(0), SLOW);
    expect(screen.getByRole("button", { name: "Повторить" })).toBeTruthy();
  });

  it("П7 двойное нажатие «Оставить мое»: одно повторное подтверждение", async () => {
    const srv = await fakeServer("ready");
    let n = 0;
    srv.setConfirm(async (b) => {
      n += 1;
      if (n === 1) throw new ApiRequestError("field_changed", 409, { field: "company", brief_value: "A", draft_value: "B" });
      return { confirmed_at: new Date().toISOString(), fields: b.seen, left: [], unseen: [] };
    });
    const onNext = vi.fn();
    const onLater = vi.fn();
    render(
      <ApiProvider api={srv.api}>
        <SessionProvider>
          <Ready>
            <MemoryRouter>
              <CompanyStep onNext={onNext} onLater={onLater} />
            </MemoryRouter>
          </Ready>
        </SessionProvider>
      </ApiProvider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Подтвердить и продолжить" }, SLOW));
    const keep = await screen.findByRole("button", { name: "Оставить мое" });
    fireEvent.click(keep);
    fireEvent.click(keep);
    await userEvent.click(await screen.findByRole("button", { name: "Подтвердить позже" }, SLOW));
    expect(onNext).not.toHaveBeenCalled();
    expect(onLater).toHaveBeenCalledTimes(1);
    await sleep(300);
    expect(srv.log.filter((l) => l.op === "confirm")).toHaveLength(2);
    expect(srv.patches().flatMap((p) => p.ops!).filter((o) => o.op === "rebase")).toHaveLength(1);
  }, 15000);

  it("подтверждение ждет идущего сохранения и шлет его версию; правка во время подтверждения уходит после него", async () => {
    const srv = await fakeServer("ready");
    let release!: () => void;
    let first = true;
    srv.setPatch(async (v, ops) => {
      if (first) {
        first = false;
        await new Promise<void>((r) => (release = r));
      }
      return srv.doPatch(v, ops);
    });
    let confirmGate!: () => void;
    srv.setConfirm(async (b) => {
      await new Promise<void>((r) => (confirmGate = r));
      if (b.version !== srv.state.version) throw new ApiRequestError("version_conflict", 409);
      return { confirmed_at: new Date().toISOString(), fields: b.seen, left: [], unseen: [] };
    });
    mount(srv.api);
    await screen.findByLabelText("Чем занимается компания", undefined, SLOW);
    const v0 = srv.state.version;
    await userEvent.click(screen.getByRole("button", { name: "Больше заявок с сайта" }));
    await waitFor(() => expect(srv.patches()).toHaveLength(1), SLOW);
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить изменения" }));
    await act(async () => {
      release();
      await sleep(50);
    });
    await waitFor(() => expect(srv.log.filter((l) => l.op === "confirm")).toHaveLength(1), SLOW);
    expect(srv.log.find((l) => l.op === "confirm")!.body!.version).toBe(v0 + 1);
    // правка во время подтверждения: PATCH со старой версией не уходит, пока подтверждение не кончилось
    fireEvent.change(box(), { target: { value: "Новый текст" } });
    await sleep(1200);
    expect(srv.patches()).toHaveLength(1);
    await act(async () => {
      confirmGate();
      await sleep(50);
    });
    expect(await screen.findByText(/Сведения о компании подтверждены/, undefined, SLOW)).toBeTruthy();
    expect(screen.queryByText(/С сайта пришли новые сведения/)).toBeNull();
    await waitFor(() => expect(companyText(srv.state)).toBe("Новый текст"), SLOW);
  }, 20000);

  clockIt("набор текста в одном поле: одна операция с последним значением", async (srv) => {
    mount(srv.api);
    await until(() => screen.getByLabelText("Чем занимается компания"));
    fireEvent.change(box(), { target: { value: "В" } });
    fireEvent.change(box(), { target: { value: "Ве" } });
    await advance(500);
    fireEvent.change(box(), { target: { value: "Вен" } });
    await advance(SAVE_DELAY_MS - 1);
    expect(srv.patches()).toHaveLength(0);
    await advance(1);
    expect(srv.patches()).toHaveLength(1);
    expect(srv.patches()[0].ops).toEqual([expect.objectContaining({ op: "set_text", field: "company", value: "Вен" })]);
  });

  it("отказ подтверждения: правки возвращаются в очередь и уходят автосохранением", async () => {
    const srv = await fakeServer("ready");
    srv.setConfirm(async () => {
      throw new ApiRequestError("http_500", 500);
    });
    mount(srv.api);
    await screen.findByLabelText("Чем занимается компания", undefined, SLOW);
    fireEvent.change(box(), { target: { value: "Текст до подтверждения" } });
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить изменения" }));
    await waitFor(() => expect(srv.log.filter((l) => l.op === "confirm")).toHaveLength(1), SLOW);
    expect(srv.log.find((l) => l.op === "confirm")!.body!.ops).toEqual([expect.objectContaining({ value: "Текст до подтверждения" })]);
    await waitFor(() => expect(companyText(srv.state)).toBe("Текст до подтверждения"), SLOW);
  });

  it("поддержка у клиента без запуска изучения: POST /start не вызывается", async () => {
    const srv = await fakeServer("ready", (s) => ({ ...s, analysis: { ...s.analysis, status: "not_started" } }));
    const api = {
      ...srv.api,
      me: async () => {
        const m = await srv.api.me();
        return m ? { ...m, support: { expires_at: "2026-12-19T00:00:00Z" } } : m;
      },
    } as Api;
    mount(api);
    expect(await screen.findByText(/Только просмотр/, undefined, SLOW)).toBeTruthy();
    await sleep(200);
    expect(srv.log.filter((l) => l.op === "start")).toHaveLength(0);
  });

  it("владелец у клиента без запуска изучения: POST /start вызывается один раз", async () => {
    const srv = await fakeServer("ready", (s) => ({ ...s, analysis: { ...s.analysis, status: "not_started" } }));
    mount(srv.api);
    await screen.findByLabelText("Чем занимается компания", undefined, SLOW);
    await waitFor(() => expect(srv.log.filter((l) => l.op === "start")).toHaveLength(1));
  });

  clockIt("без права записи правка ничего не шлет", async (srv) => {
    const wrapper = ({ children }: { children: ReactNode }) => <ApiProvider api={srv.api}>{children}</ApiProvider>;
    const { result } = renderHook(() => useCompanyDraft({ canWrite: false }), { wrapper });
    await until(() => expect(result.current.load.status).toBe("ready"));
    act(() => result.current.edit({ op: "set_text", field: "company", item_id: "i1", value: "x" }));
    await advance(1200);
    expect(srv.patches()).toHaveLength(0);
    expect(result.current.dirty()).toBe(false);
  });
});

describe("включено ли «О компании»: сбой не запоминается", () => {
  it("сбой GET дает «выключено», следующий экран спрашивает снова", async () => {
    resetCompanyOnCache();
    const base = createMockApi(memoryStorage(), "?mock=connected&mock_login=1&mock_company=ready");
    const get = vi.fn().mockRejectedValueOnce(new ApiRequestError("http_500", 500)).mockImplementation(() => base.getCompanyProfile());
    const api = { ...base, getCompanyProfile: get } as Api;
    function Show() {
      const c = useCompanyOn();
      return <p>{c.on === null ? "ждем" : c.on ? "включено" : "выключено"}</p>;
    }
    const tree = () => (
      <ApiProvider api={api}>
        <SessionProvider>
          <Ready>
            <Show />
          </Ready>
        </SessionProvider>
      </ApiProvider>
    );
    const r = render(tree());
    expect(await screen.findByText("выключено", undefined, SLOW)).toBeTruthy();
    r.unmount();
    render(tree());
    expect(await screen.findByText("включено", undefined, SLOW)).toBeTruthy();
    expect(get).toHaveBeenCalledTimes(2);
    resetCompanyOnCache();
  });
});

/** Сервер как в PR 967: too_long по пределу поля, item_not_found по id; пачка применяется целиком или никак. */
const LIMITS: Record<string, number> = { company: 5000, price_note: 2000, topic: 1000 };
async function strictServer() {
  const srv = await fakeServer("ready");
  const check = (ops: CompanyDraftOp[]) => {
    let s = srv.state;
    for (const o of ops) {
      const f = s.fields.find((x) => x.id === o.field);
      const lim = LIMITS[o.field] ?? 5000;
      if (f && (o.op === "add" || o.op === "set_text") && (o.value ?? "").length > lim) throw new ApiRequestError("too_long", 422, { field: o.field, limit: lim });
      if (f && o.item_id && o.op !== "add" && !f.items.some((i) => i.id === o.item_id)) throw new ApiRequestError("item_not_found", 422, { field: o.field });
      s = applyOps(s, [o]);
    }
  };
  srv.setPatch(async (v, ops) => {
    if (v === srv.state.version) check(ops);
    return srv.doPatch(v, ops);
  });
  return srv;
}
const goal = (s: CompanyProfileState) => s.questions.find((q) => q.id === "q_goal")!.options.filter((o) => o.preselected).map((o) => o.id);

describe("отказ 422 не стопорит очередь (повторная приемка «сломай», Р1-Р2)", () => {
  it("Р1 своя цена длиннее предела поля: строка снята с текстом про предел, следующие правки сохраняются", async () => {
    const srv = await strictServer();
    mount(srv.api);
    const block = await screen.findByRole("region", { name: "Цены, цифры и обещания" }, SLOW);
    await userEvent.click(within(block).getAllByRole("button", { name: /Добавить свою|Дополнить/ })[0]);
    const input = within(block).getByRole("textbox") as HTMLInputElement;
    expect(input.maxLength).toBe(2000);
    fireEvent.change(input, { target: { value: "Цена ".repeat(500) } });
    await userEvent.click(within(block).getByRole("button", { name: "Добавить" }));
    expect(await screen.findByText(/можно не больше 2000 знаков\. Строка не сохранена/, undefined, SLOW)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Узнаваемость компании" }));
    await waitFor(() => expect(goal(srv.state)).toContain("brand"), SLOW);
    expect(screen.queryByText(/^Цена Цена/)).toBeNull();
  }, 20000);

  it("Р2 элемент убран в другой вкладке: правка его снята, ответ на вопрос сохранен", async () => {
    const srv = await strictServer();
    mount(srv.api);
    await screen.findByRole("list", { name: "Услуги и товары" }, SLOW);
    const s0 = srv.state;
    Object.assign(s0, { ...applyOps(s0, [{ op: "remove", field: "services", item_id: "i4" }]), version: s0.version + 1 });
    const list = screen.getByRole("list", { name: "Услуги и товары" });
    await userEvent.click(within(list).getByRole("button", { name: "Изменить: Расчет воздухообмена" }));
    await userEvent.click(within(list).getByRole("button", { name: "Выше: Расчет воздухообмена" }));
    await userEvent.click(screen.getByRole("button", { name: "Узнаваемость компании" }));
    await waitFor(() => expect(goal(srv.state)).toContain("brand"), SLOW);
    expect(await screen.findByText(/Строку уже убрали или изменили в другом месте/, undefined, SLOW)).toBeTruthy();
  }, 20000);

  it("длинный текст описания держится на экране, подтверждение не уходит, пока его не сократят", async () => {
    const srv = await strictServer();
    mount(srv.api);
    await screen.findByLabelText("Чем занимается компания", undefined, SLOW);
    const long = "а".repeat(5200);
    fireEvent.change(box(), { target: { value: long } });
    expect(await screen.findByText(/можно не больше 5000 знаков\. Сократите его/, undefined, SLOW)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Узнаваемость компании" }));
    await waitFor(() => expect(goal(srv.state)).toContain("brand"), SLOW);
    expect(box().value.length).toBe(5200);
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить изменения" }));
    expect(await screen.findAllByText(/можно не больше 5000 знаков/)).not.toHaveLength(0);
    expect(srv.log.filter((l) => l.op === "confirm")).toHaveLength(0);
    fireEvent.change(box(), { target: { value: "Коротко" } });
    await waitFor(() => expect(companyText(srv.state)).toBe("Коротко"), SLOW);
  }, 20000);
});

describe("синхронизация: защиты внутри хука", () => {
  clockIt("повтор при сбое сети дольше ожидания смены проекта: после смены запись не идет", async (srv) => {
    let fail = true;
    srv.setPatch(async (v, ops) => {
      if (fail) throw new ApiRequestError("network", 0);
      return srv.doPatch(v, ops);
    });
    const r = mount(srv.api);
    await until(() => screen.getByLabelText("Чем занимается компания"));
    await clickWithClock(screen.getByRole("button", { name: "Больше заявок с сайта" }));
    await until(() => expect(srv.patches()).toHaveLength(1));
    setActiveProject("project-B");
    fail = false;
    await advance(4600);
    expect(srv.patches().filter((p) => p.project === "project-B")).toHaveLength(0);
    r.unmount();
    setActiveProject(null);
  }, 20000);

  clockIt("связь пропала, сайт сменили до повтора: правки прежнего сайта не уходят никуда, кабинет просит проверить (Issue #1269)", async (srv) => {
    srv.setPatch(async () => {
      throw new ApiRequestError("network", 0);
    });
    const me = async (project?: string) => {
      const m = (await srv.api.me())!;
      return project ? { ...m, client: { ...m.client, id: project } } : m;
    };
    const api = { ...srv.api, me, selectProject: async () => undefined, forScreen: undefined } as unknown as Api;
    let switchTo!: (id: string) => Promise<unknown>;
    function Page() {
      switchTo = useSession().switchProject;
      return <CompanyProfileScreen />;
    }
    render(
      <ApiProvider api={api}>
        <SessionProvider>
          <Ready>
            <MemoryRouter>
              <Routes>
                <Route element={<Layout />}>
                  <Route index element={<Page />} />
                </Route>
              </Routes>
            </MemoryRouter>
          </Ready>
        </SessionProvider>
      </ApiProvider>,
    );
    await until(() => screen.getByLabelText("Чем занимается компания"));
    const own = activeProject();
    await clickWithClock(screen.getByRole("button", { name: "Больше заявок с сайта" }));
    await until(() => expect(srv.patches()).toHaveLength(1));
    let switched = false;
    void switchTo("project-B").then(() => (switched = true));
    await until(() => expect(switched).toBe(true)); // смена сайта ждет сохранения не дольше трех секунд
    await until(() => screen.getByText(/Кабинет сменился, пока сохранялись изменения/));
    expect(srv.patches().every((p) => p.project === own)).toBe(true);
  }, 20000);

  it("первая правка сохранилась, вторая ждала ее, а сайт уже сменили: вторая никуда не уходит, о ней сказано (Issue #1269)", async () => {
    const srv = await fakeServer("ready");
    let gate!: () => void;
    const slow = new Promise<void>((r) => (gate = r));
    srv.setPatch(async (v, ops) => {
      await slow;
      return srv.doPatch(v, ops);
    });
    const r = mount(srv.api);
    await screen.findByLabelText("Чем занимается компания", undefined, SLOW);
    const own = activeProject();
    const left = watchLeft();
    await userEvent.click(screen.getByRole("button", { name: "Больше заявок с сайта" }));
    await waitFor(() => expect(srv.patches()).toHaveLength(1), SLOW);
    await userEvent.click(screen.getByRole("button", { name: "Узнаваемость компании" }));
    setActiveProject("project-B");
    r.unmount();
    expect(left).toEqual([]); // первая еще в пути
    gate();
    await waitFor(() => expect(left).toEqual([own]));
    await sleep(50);
    expect(srv.patches()).toHaveLength(1);
    expect(left).toHaveLength(1);
    setActiveProject(null);
  });

  /** Правка не ушла (fail) и ждет повтора, при one = false за ней ждет вторая; затем сайт сменили и экран закрылся. */
  async function leaveWhileRetrying(srv: Awaited<ReturnType<typeof fakeServer>>, fail: () => Error, tries: number, { one = false, project = "project-B" as string | null, after = () => undefined as void } = {}) {
    srv.setPatch(async () => {
      throw fail();
    });
    const r = mount(srv.api);
    await until(() => screen.getByLabelText("Чем занимается компания"));
    const own = activeProject();
    const left = watchLeft();
    await clickWithClock(screen.getByRole("button", { name: "Больше заявок с сайта" }));
    await until(() => expect(srv.patches()).toHaveLength(tries));
    if (!one) await clickWithClock(screen.getByRole("button", { name: "Узнаваемость компании" }));
    if (project) setActiveProject(project);
    after();
    r.unmount();
    await advance(40_000);
    expect(srv.patches()).toHaveLength(tries);
    return { own, left };
  }

  clockIt("вторая правка ждала повтора первой: предупреждение одно на обе", async (srv) => {
    const { own, left } = await leaveWhileRetrying(srv, () => new ApiRequestError("network", 0), 1);
    expect(left).toEqual([own]);
  }, 20000);

  clockIt("сайт сменили в паузе после серии конфликтов версий: о правках тоже сказано", async (srv) => {
    const { own, left } = await leaveWhileRetrying(srv, () => new ApiRequestError("version_conflict", 409), 4, { one: true });
    expect(left).toEqual([own]);
  }, 20000);

  clockIt("после смены вошел другой человек: о чужих правках ему не говорим", async (srv) => {
    const before = expectedAccount();
    const { left } = await leaveWhileRetrying(srv, () => new ApiRequestError("network", 0), 1, { after: () => setExpectedAccount("другой") });
    setExpectedAccount(before);
    expect(left).toEqual([]);
  }, 20000);

  clockIt("в той же вкладке на том же сайте вошел другой человек: правка прежнего от его имени не уходит", async (srv) => {
    const before = expectedAccount();
    const { left } = await leaveWhileRetrying(srv, () => new ApiRequestError("network", 0), 1, { project: null, after: () => setExpectedAccount("другой") });
    setExpectedAccount(before);
    expect(left).toEqual([]);
  }, 20000);

  clockIt("запись оборвалась уже после смены сайта: о ней сказал клиент API, второго предупреждения нет", async (srv) => {
    let drop!: () => void;
    srv.setPatch(() => new Promise((_, no) => (drop = () => no(new ApiRequestError("network", 0)))));
    const r = mount(srv.api);
    await until(() => screen.getByLabelText("Чем занимается компания"));
    const left = watchLeft();
    await clickWithClock(screen.getByRole("button", { name: "Больше заявок с сайта" }));
    await until(() => expect(srv.patches()).toHaveLength(1));
    setActiveProject("project-B");
    r.unmount();
    drop();
    await advance(40_000);
    expect(srv.patches()).toHaveLength(1);
    expect(left).toEqual([]); // подделка сигнала не дает: его проверяет client.test.ts
  }, 20000);

  it("второе подтверждение, пока идет первое, не уходит", async () => {
    const srv = await fakeServer("ready");
    let gate!: () => void;
    srv.setConfirm(async (b) => {
      await new Promise<void>((r) => (gate = r));
      return { confirmed_at: new Date().toISOString(), fields: b.seen, left: [], unseen: [] };
    });
    const wrapper = ({ children }: { children: ReactNode }) => <ApiProvider api={srv.api}>{children}</ApiProvider>;
    const { result } = renderHook(() => useCompanyDraft({ canWrite: true }), { wrapper });
    await waitFor(() => expect(result.current.load.status).toBe("ready"));
    let first!: Promise<unknown>;
    let second!: Awaited<ReturnType<typeof result.current.confirm>>;
    await act(async () => {
      first = result.current.confirm(["company"]);
      second = await result.current.confirm(["company"]);
    });
    expect(second.kind).toBe("error");
    await act(async () => {
      gate();
      await first;
    });
    expect(srv.log.filter((l) => l.op === "confirm")).toHaveLength(1);
  });
});

describe("split422: какая правка виновата в отказе 422", () => {
  const known = new Set(["i2", "i3"]);
  const choose: CompanyDraftOp = { op: "choose", field: "q_goal", value: "brand" };
  it("предел числа строк (too_long, limit 60): снимается новая строка, остальное уходит", () => {
    const add: CompanyDraftOp = { op: "add", field: "services", item_id: "nabc", value: "Длинная строка ".repeat(10) };
    const r = split422(new ApiRequestError("too_long", 422, { field: "services", limit: 60 }), [add, choose], known);
    expect(r).toMatchObject({ fix: [], drop: [add], rest: [choose] });
    expect(r.text).toBe("В поле «Услуги и товары» не больше 60 строк. Новая строка не сохранена: уберите лишнее и добавьте ее снова.");
  });
  it("предел знаков: набор текста держится для исправления, длинная новая строка снимается", () => {
    const text: CompanyDraftOp = { op: "set_text", field: "company", item_id: "i1", value: "а".repeat(5001) };
    const r = split422(new ApiRequestError("too_long", 422, { field: "company", limit: 5000 }), [text, choose], known);
    expect(r).toMatchObject({ fix: [text], drop: [], rest: [choose] });
    const add: CompanyDraftOp = { op: "add", field: "price_note", item_id: "nx", value: "ц".repeat(2001) };
    expect(split422(new ApiRequestError("too_long", 422, { field: "price_note", limit: 2000 }), [add, choose], known)).toMatchObject({ fix: [], drop: [add], rest: [choose] });
  });
  it("item_not_found: снимается правка неизвестного элемента, но не правка строки, добавленной в той же пачке", () => {
    const add: CompanyDraftOp = { op: "add", field: "services", item_id: "nnew", value: "Новая" };
    const move: CompanyDraftOp = { op: "move", field: "services", item_id: "i4", value: "0" };
    const prio: CompanyDraftOp = { op: "mark_priority", field: "services", item_id: "nnew", value: "1" };
    const r = split422(new ApiRequestError("item_not_found", 422, { field: "services" }), [add, move, prio, choose], known);
    expect(r).toMatchObject({ fix: [], drop: [move], rest: [add, prio, choose] });
  });
  it("виноватого не узнать: пусто, пачка снимается целиком вызывающим", () => {
    const r = split422(new ApiRequestError("bad_value", 422), [choose], known);
    expect(r.fix.length + r.drop.length).toBe(0);
  });
});

describe("напечатанное без «Добавить» не теряется (№1778)", () => {
  const noRegions = (s: CompanyProfileState): CompanyProfileState => ({
    ...s, required_missing: ["regions"], fields: s.fields.map((f) => (f.id === "regions" ? { ...f, items: [] } : f)),
  });
  const regions = (s: CompanyProfileState) => s.fields.find((f) => f.id === "regions")!.items.map((i) => i.text);
  const block = () => screen.getByRole("heading", { name: "Регионы работы" }).closest(".cp-field") as HTMLElement;
  async function typeRegion(text: string) {
    await screen.findByRole("heading", { name: "Регионы работы" }, SLOW);
    await userEvent.click(within(block()).getByRole("button", { name: "Дополнить" }));
    fireEvent.change(within(block()).getByRole("textbox"), { target: { value: text } });
  }

  it("подтверждение забирает напечатанное, обязательное поле больше не просят", async () => {
    const srv = await fakeServer("ready", noRegions);
    mount(srv.api);
    await screen.findByText(/Не заполнено обязательное: Регионы работы/, undefined, SLOW);
    await typeRegion("  Тверь ");
    expect(screen.queryByText(/Не заполнено обязательное/)).toBeNull();
    const own = screen.getAllByRole("button", { name: "Свой вариант" }).at(-1)!;
    const question = own.closest("fieldset") as HTMLElement;
    await userEvent.click(own);
    fireEvent.change(within(question).getByRole("textbox"), { target: { value: "Свой ответ" } });
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить изменения" }));
    await waitFor(() => expect(srv.log.filter((l) => l.op === "confirm")).toHaveLength(1), SLOW);
    expect(regions(srv.state)).toEqual(["Тверь"]);
    expect(srv.state.questions.some((q) => q.own === "Свой ответ")).toBe(true);
    await waitFor(() => expect(within(block()).queryByRole("textbox")).toBeNull());
    expect(within(block()).getByText("Тверь")).toBeTruthy();
    expect(srv.patches()).toHaveLength(0); // одним запросом с подтверждением и без повтора
  }, 20000);

  it("уход с экрана сохраняет напечатанное, перезагрузка переспрашивает, «Отмена» и пробелы ничего не пишут", async () => {
    const srv = await fakeServer("ready", noRegions);
    const view = mount(srv.api);
    const asks = () => {
      const e = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(e);
      return e.defaultPrevented;
    };
    await typeRegion("   ");
    expect(asks()).toBe(false);
    expect(within(block()).getByRole("button", { name: "Добавить" })).toHaveProperty("disabled", true);
    fireEvent.change(within(block()).getByRole("textbox"), { target: { value: "Псков" } });
    expect(asks()).toBe(true);
    await userEvent.click(within(block()).getByRole("button", { name: "Отмена" }));
    expect(asks()).toBe(false);
    await typeRegion("Тула");
    view.unmount();
    await waitFor(() => expect(regions(srv.state)).toEqual(["Тула"]), SLOW);
  }, 20000);

  it("отказ подтверждения: напечатанное остается на экране строкой", async () => {
    const srv = await fakeServer("ready", noRegions);
    srv.setConfirm(async () => { throw new ApiRequestError("service_hold", 409); });
    mount(srv.api);
    await typeRegion("Тверь");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить изменения" }));
    await screen.findByText(/Работа по проекту приостановлена/, undefined, SLOW);
    expect(within(block()).getByText("Тверь")).toBeTruthy();
  }, 20000);

  const reading = (s: CompanyProfileState): CompanyProfileState => ({
    ...s, analysis: { ...s.analysis, status: "running" }, fields: s.fields.map((f) => (f.id === "company" ? { ...f, items: [] } : f)),
  });
  const about = (s: CompanyProfileState) => s.fields.find((f) => f.id === "company")!.items.map((i) => i.text);
  const field = () => screen.getByRole("heading", { name: "Чем занимается компания" }).closest(".cp-field") as HTMLElement;
  async function typeAbout(srv: Awaited<ReturnType<typeof fakeServer>>) {
    await screen.findByRole("heading", { name: "Чем занимается компания" }, SLOW);
    await userEvent.click(within(field()).getByRole("button", { name: "Дополнить" }));
    fireEvent.change(within(field()).getByRole("textbox"), { target: { value: "Шьем шторы" } });
    srv.siteText("Описание с сайта");
    await waitFor(() => expect(within(field()).getAllByRole("textbox")).toHaveLength(2), SLOW); // принес опрос
  }

  it.each(["Добавить", "Подтвердить изменения", "уход"])("описание пришло с сайта, пока печатали свое: %s сохраняет свое", async (how) => {
    const srv = await fakeServer("ready", reading);
    const view = mount(srv.api);
    await typeAbout(srv);
    if (how === "уход") view.unmount();
    else await userEvent.click(screen.getByRole("button", { name: how }));
    await waitFor(() => expect(about(srv.state)).toEqual(["Шьем шторы"]), SLOW);
    if (how === "уход") return;
    expect((within(field()).getByRole("textbox") as HTMLTextAreaElement).value).toBe("Шьем шторы");
    expect(screen.queryByText(/не подходит/)).toBeNull();
  }, 20000);

  it.each([true, false])("«Добавить» нажали раньше, чем пришло описание, а сохранение ушло позже (опрос успел: %s)", async (polled) => {
    const srv = await fakeServer("ready", reading);
    const wrapper = ({ children }: { children: ReactNode }) => <ApiProvider api={srv.api}>{children}</ApiProvider>;
    const { result } = renderHook(() => useCompanyDraft({ canWrite: true }), { wrapper });
    await waitFor(() => expect(result.current.load.status).toBe("ready"), SLOW);
    act(() => result.current.edit({ op: "add", field: "company", item_id: "n1", value: "Шьем" }));
    srv.siteText("Описание с сайта");
    if (polled) await act(async () => { await result.current.reload("diff"); }); // правка еще в очереди
    act(() => result.current.edit({ op: "set_text", field: "company", item_id: "n1", value: "Шьем шторы" }));
    await act(async () => { await result.current.flushAll(); });
    expect(about(srv.state)).toEqual(["Шьем шторы"]);
    expect(result.current.saveError).toBeNull();
  }, 20000);

  it("описание с сайта поправили, убрали и вписали свое до сохранения: свое остается", async () => {
    const srv = await fakeServer("ready");
    srv.siteText("Описание с сайта");
    const wrapper = ({ children }: { children: ReactNode }) => <ApiProvider api={srv.api}>{children}</ApiProvider>;
    const { result } = renderHook(() => useCompanyDraft({ canWrite: true }), { wrapper });
    await waitFor(() => expect(result.current.load.status).toBe("ready"), SLOW);
    act(() => {
      result.current.edit({ op: "set_text", field: "company", item_id: "i-site", value: "Правка" });
      result.current.edit({ op: "remove", field: "company", item_id: "i-site" });
      result.current.edit({ op: "add", field: "company", item_id: "n1", value: "Свое" });
    });
    await act(async () => { await result.current.flushAll(); });
    expect(srv.patches().at(-1)!.ops!.map((o) => [o.op, o.value ?? null])).toEqual([["set_text", "Правка"], ["remove", null], ["set_text", "Свое"]]);
    expect(about(srv.state)).toEqual(["Свое"]);
  }, 20000);

  it("fitSingle: убранное свое не трогает пришедшее с сайта, чужие поля и свои сохраненные строки прежние", async () => {
    const srv = await fakeServer("ready", reading);
    srv.siteText("Описание с сайта");
    const add = { op: "add", field: "company", item_id: "n1", value: "Свое" } as CompanyDraftOp;
    expect(fitSingle([add, { op: "remove", field: "company", item_id: "n1" }], srv.state)).toEqual([]);
    const other = [{ ...add, field: "regions" }, { op: "set_text", field: "company", item_id: "i-site", value: "Правка" }] as CompanyDraftOp[];
    expect(fitSingle(other, srv.state)).toEqual(other);
    expect(fitSingle([add], null)).toEqual([add]);
  });

  it("«Дополнить позже» и смена проекта дописывают напечатанное (flushAll)", async () => {
    const empty = (s: CompanyProfileState): CompanyProfileState => ({ ...s, fields: s.fields.map((f) => (f.id === "company" ? { ...f, items: [] } : f)) });
    const srv = await fakeServer("ready", empty);
    const wrapper = ({ children }: { children: ReactNode }) => <ApiProvider api={srv.api}>{children}</ApiProvider>;
    const { result } = renderHook(() => useCompanyDraft({ canWrite: true }), { wrapper });
    await waitFor(() => expect(result.current.load.status).toBe("ready"), SLOW);
    act(() => result.current.type("company|x", { op: "add", field: "company", item_id: "n1", value: "Свое описание" }));
    expect(result.current.dirty()).toBe(true);
    await act(async () => { await result.current.flushAll(); });
    expect(srv.state.fields.find((f) => f.id === "company")!.items.map((i) => i.text)).toEqual(["Свое описание"]);
    expect(result.current.typed).toEqual({});
  }, 20000);
});
