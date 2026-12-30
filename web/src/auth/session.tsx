import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Navigate, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useApi } from "../api/context";
import { onProjectChanged, onProjectLost, onUnauthorized } from "../api/events";
import { expectedAccount, onAccountChanged, onOtherTabAccountChange, setExpectedAccount } from "../api/account";
import { leaveAccount, pageNav } from "./accountSwitch";
import { activeProject, setActiveProject, setTabView, settleBeforeProjectSwitch } from "../api/project";
import { ApiRequestError, type Me, type PlatformRole, type Project, type ProjectInput } from "../api/types";
import { ErrorState, LoadingBlock, toast } from "../ui/kit";
import { isSeat, isTeam } from "../roles";
import { chosenStart, staffStartPath } from "../startPage";
import { errorText, projectErrorText } from "../errors";
import { clearDiscoverCache } from "../discoverCache";
import { forgetErrors } from "../lastError";
import { clearBriefDrafts, pruneBriefDrafts } from "../briefDrafts";
import { clearReturn, rememberReturn, takeReturn } from "./returnTo";

type SessionState =
  | { status: "loading" }
  /** reason: expired, сервер ответил 401, пока человек работал (Issue #575); logout, человек вышел сам. Нет причины: пришел без входа. */
  | { status: "anon"; reason?: "expired" | "logout" }
  /** noCabinet: вход есть, а кабинета для него нет (доступ закрыт или еще не открыт). */
  | { status: "error"; message: string; noCabinet?: boolean }
  | { status: "ready"; me: Me };

interface Ctx {
  state: SessionState;
  refresh: () => Promise<void>;
  /** Перечитать /api/me без смены экрана: сбой и пустой ответ ничего не меняют (выход заметит следующий запрос).
   * false: на экране прежние данные, повторять решает экран. */
  refreshQuiet: () => Promise<boolean>;
  /** Бросает ошибку, если сервер не закрыл сессию. */
  logout: () => Promise<void>;
  /** Выйти из всех аккаунтов этого браузера (общий компьютер). Бросает ошибку, если сервер не ответил. */
  logoutBrowser: () => Promise<void>;
  /** Сменить аккаунт без повторного входа (docs/ACCOUNT-SWITCH.md): кабинет загружается заново под другим человеком. */
  switchAccount: (key: string) => Promise<void>;
  /** Выбрать проект (решение 107): сервер запоминает выбор для браузера, вкладка шлет его заголовком; экраны перечитываются. */
  /** false: пока шло переключение, человек выбрал другое или его отменил signal; показывать и открывать нужно не это. */
  switchProject: (id: string, signal?: AbortSignal) => Promise<boolean>;
  /** Создать проект и сразу выбрать его. Ошибки сервера (project_limit, project_exists, bad_name, bad_url) пробрасываются. */
  addProject: (input: ProjectInput) => Promise<Project>;
  /** Переименовать проект (только владелец проекта). */
  renameProject: (id: string, name: string) => Promise<void>;
}
const SessionCtx = createContext<Ctx | null>(null);

/**
 * Проект вкладки совпадает с тем, что назвал сервер; в режиме «поддержка» проекта вкладки нет (заголовок другого
 * проекта сервер отклоняет 409 project_mismatch, кроме /api/me). Вместе с ним запоминается, что показывает вкладка:
 * клиент API сверяет с этим каждый ответ (A10-01, Issue #623).
 */
function rememberProject(me: Me | null) {
  setActiveProject(me && !me.support ? me.client.id : null);
  setTabView(me?.client ? { client: me.client.id, support: Boolean(me.support) } : null);
}

/** Чей кабинет во вкладке. Несохраненные правки анкеты другого человека, вошедшего раньше в этой вкладке, не храним
 * (Issue #694). */
function rememberAccount(me: Me | null) {
  setExpectedAccount(me?.user?.id ?? null); // заголовок аккаунта вкладки: смена в другой вкладке даст 409 и перезагрузку
  if (me?.user?.id) pruneBriefDrafts(me.user.id);
}

/** Самая большая задержка setTimeout; больше браузер считает нулем. */
const MAX_DELAY = 2 ** 31 - 1;
/** Как часто вкладка перечитывает /api/me после срока поддержки, если сервер еще не подтвердил ее конец. */
const SUPPORT_END_RETRY = 15_000;

export function SessionProvider({ children }: { children: ReactNode }) {
  const api = useApi();
  const [state, setState] = useState<SessionState>({ status: "loading" });

  // Проект вкладки и сверка ответов меняются в той же отрисовке, что и экраны (A10-07, Issue #623): пока на странице
  // экран прежнего проекта, его запросы идут с прежним заголовком, а экраны нового проекта монтируются уже с новым.
  useLayoutEffect(() => {
    if (state.status === "ready") rememberProject(state.me);
    else if (state.status === "anon") rememberProject(null);
  }, [state]);

  // Кабинет уже на экране: предел ожидания /api/me его не закрывает, введенное в полях не пропадает.
  const shown = useRef(false);
  shown.current = state.status === "ready";

  // Номер последнего чтения /api/me для смены кабинета: ответ чтения, начатого раньше, его итог не заменяет.
  const epoch = useRef(0);
  // Цель переключения, пока /api/me нового проекта не показан: ее читает и refresh() экрана прежнего сайта, начатый во
  // время переключения, и повтор после сбоя. reading: чтение еще идет.
  const wanted = useRef<{ id: string; reading: boolean } | null>(null);
  /** project: прочитать /api/me сразу с этим проектом, не трогая проект вкладки до ответа (переключение, A10-07). */
  const load = useCallback(
    async (project?: string) => {
      const mine = ++epoch.current;
      const target = project ?? wanted.current?.id;
      wanted.current = target ? { id: target, reading: true } : null;
      try {
        const me = await (shown.current ? api.me(target) : api.me(target, true));
        // Правки, введенные до ответа, дописываются в прежний проект: заголовок вкладки еще прежний
        if (target) await settleBeforeProjectSwitch();
        if (epoch.current !== mine) return;
        wanted.current = null;
        rememberAccount(me);
        // Причину прежнего «не вошли» (сеанс закончился) обновление не стирает
        setState((s) => (me ? { status: "ready", me } : s.status === "anon" ? s : { status: "anon" }));
        epoch.current += 1;
      } catch (e) {
        if (epoch.current !== mine) return;
        // Выбранный проект недоступен: следующее чтение без него, сервер назовет доступный
        const lost = e instanceof ApiRequestError && e.code === "project_not_found";
        wanted.current = target && !lost ? { id: target, reading: false } : null;
        setState({ status: "error", message: errorText(e), noCabinet: e instanceof ApiRequestError && e.code === "no_client" });
      }
    },
    [api],
  );
  const refresh = useCallback(() => load(), [load]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // Несколько экранов могут одновременно получить ответ «не тот проект»: /api/me перечитывается один раз. Сигнал,
  // пришедший во время чтения (и во время повтора, №1206), дает еще одно: чтение могло уйти до начала поддержки или получить отказ (проект пропал).
  const quiet = useRef<{ at: number; again: boolean; run: Promise<boolean> } | null>(null);
  const refreshQuiet = useCallback(() => {
    const at = epoch.current;
    if (quiet.current?.at === at) {
      quiet.current.again = true;
      return quiet.current.run;
    }
    const mine = { at, again: false, run: Promise.resolve(false) };
    const read = async () => {
      const me = await api.me();
      if (!me || epoch.current !== at) return false;
      if (!wanted.current?.reading) wanted.current = null; // показан сайт сервера: прежний неудачный выбор забыт
      rememberAccount(me);
      setState({ status: "ready", me });
      return true;
    };
    quiet.current = mine;
    const readAll = async () => {
      let done: boolean;
      do {
        mine.again = false;
        done = await read().catch(() => false); // сбой: экран остается прежним
      } while (mine.again && epoch.current === at);
      // В том же шаге, что и последняя проверка: сигнал после нее начнет новое чтение, а не потеряется
      if (quiet.current === mine) quiet.current = null;
      return done;
    };
    mine.run = readAll();
    return mine.run;
  }, [api]);

  /** Вышли из аккаунта: поздний ответ /api/me, начатого до выхода, кабинет не возвращает. */
  const forgetReads = () => {
    epoch.current += 1;
    wanted.current = null;
  };

  // Выход считается выполненным, только когда сервер закрыл сессию. Иначе cookie жива, а экран врет.
  const logout = useCallback(async () => {
    await api.logout();
    forgetReads();
    clearReturn();
    forgetErrors();
    clearDiscoverCache();
    clearBriefDrafts();
    setActiveProject(null);
    setExpectedAccount(null);
    setState({ status: "anon", reason: "logout" });
  }, [api]);

  const logoutBrowser = useCallback(async () => {
    await api.logoutBrowser();
    forgetErrors();
    forgetReads();
    leaveAccount();
    setState({ status: "anon", reason: "logout" });
  }, [api]);

  // Состояние экранов прежнего аккаунта не переиспользуется: после ответа сервера страница загружается с нуля.
  const switchAccount = useCallback(
    async (key: string) => {
      await api.switchAccount(key);
      leaveAccount();
      pageNav.home();
    },
    [api],
  );

  // Сначала данные нового проекта, потом одним шагом смена проекта вкладки и экранов (A10-07, Issue #623): до ответа
  // /api/me экран прежнего проекта пишет в прежний проект, а не в новый.
  // Последний выбор сайта и сколько выборов еще идет. Ответы приходят в любом порядке, а действует выбранное последним
  // и на экране, и на сервере (Issue #1206).
  const pick = useRef({ n: 0, id: "", pending: 0 });
  const shownProject = useRef<string | undefined>(undefined);
  shownProject.current = state.status === "ready" ? state.me.client.id : undefined;
  const switchProject = useCallback(
    async (id: string, signal?: AbortSignal) => {
      // уже показан и менять его никто не собирается
      if (id === shownProject.current && !pick.current.pending) return true;
      // идущее чтение прежнего выбора кабинет уже не меняет
      if (pick.current.pending) forgetReads();
      const mine = ++pick.current.n;
      pick.current.id = id;
      pick.current.pending += 1;
      let sent = mine;
      // отмена это выбор показанного сайта: поздний ответ экран не меняет, а сервер catchUp возвращает к нему.
      // Более новый выбор человека она не трогает
      const cancel = () => {
        const stay = shownProject.current;
        if (mine !== pick.current.n || !stay) return;
        forgetReads();
        pick.current.n += 1;
        pick.current.id = stay;
      };
      signal?.addEventListener("abort", cancel);
      // наш запрос мог прийти на сервер позже более нового: повторяем за ним последний выбор
      const catchUp = async () => {
        while (sent !== pick.current.n) {
          sent = pick.current.n;
          await api.selectProject(pick.current.id).catch(() => {});
        }
      };
      try {
        try {
          await api.selectProject(id);
        } catch (e) {
          if (mine === pick.current.n) {
            // выбор не удался: действует показанный сайт, и сервер возвращаем к нему (прежний ответ мог его сменить)
            const stay = shownProject.current;
            if (stay) {
              pick.current.id = stay;
              await api.selectProject(stay).catch(() => {});
              await catchUp();
            }
            throw e;
          }
        }
        if (mine === pick.current.n) await load(id);
        await catchUp();
        return mine === pick.current.n;
      } finally {
        signal?.removeEventListener("abort", cancel);
        pick.current.pending -= 1;
      }
    },
    [api, load],
  );
  const addProject = useCallback(
    async (input: ProjectInput) => {
      const project = await api.createProject(input);
      // новый сайт это тоже выбор: начатое до него переключение его не перебивает
      pick.current.n += 1;
      pick.current.id = project.id;
      await load(project.id);
      return project;
    },
    [api, load],
  );
  const renameProject = useCallback(
    async (id: string, name: string) => {
      await api.renameProject(id, name);
      await refreshQuiet();
    },
    [api, refreshQuiet],
  );

  useEffect(
    () =>
      onUnauthorized(() => {
        setActiveProject(null);
        wanted.current = null;
        forgetErrors();
        clearDiscoverCache();
        // Был вход, и сервер перестал его признавать: сеанс закончился. На экране входа скажем об этом (Issue #575).
        setState((s) => (s.status === "ready" ? { status: "anon", reason: "expired" } : s.status === "anon" ? s : { status: "anon" }));
      }),
    [],
  );
  // Проект вкладки пропал у человека: забыт в клиенте API, сервер назовет доступный
  useEffect(() => onProjectLost(() => void refreshQuiet()), [refreshQuiet]);
  // Сервер выполнил запрос не по тому кабинету, что показан (поддержка началась или кончилась в другой вкладке)
  useEffect(() => onProjectChanged(() => void refreshQuiet()), [refreshQuiet]);
  // Конец режима поддержки по сроку (A10-01, Issue #623): вкладка сама перечитывает /api/me и уходит из чужого кабинета.
  // Часы компьютера могут спешить, а сеть пропасть: чтение повторяется, пока сервер не назовет кабинет без поддержки.
  const supportUntil = state.status === "ready" ? (state.me.support?.expires_at ?? null) : null;
  useEffect(() => {
    if (!supportUntil) return;
    const at = new Date(supportUntil).getTime();
    if (!Number.isFinite(at)) return;
    let t: ReturnType<typeof setTimeout>;
    const arm = (least: number) => {
      const wait = Math.min(MAX_DELAY, Math.max(least, at - Date.now() + 1000));
      t = setTimeout(() => {
        void refreshQuiet();
        arm(SUPPORT_END_RETRY);
      }, wait);
    };
    arm(1000);
    return () => clearTimeout(t);
  }, [supportUntil, refreshQuiet]);
  // Аккаунт сменили в другой вкладке: сервер ответил 409 account_changed или пришел сигнал вкладки. Экран прежнего
  // аккаунта не показываем ни секунды дольше: забываем проект вкладки и загружаемся заново.
  useEffect(() => {
    const restart = () => {
      setActiveProject(null);
      pageNav.reload();
    };
    const offServer = onAccountChanged(restart);
    const offTab = onOtherTabAccountChange(() => {
      if (expectedAccount() !== null) restart();
    });
    return () => {
      offServer();
      offTab();
    };
  }, []);

  const value = useMemo(
    () => ({ state, refresh, refreshQuiet, logout, logoutBrowser, switchAccount, switchProject, addProject, renameProject }),
    [state, refresh, refreshQuiet, logout, logoutBrowser, switchAccount, switchProject, addProject, renameProject],
  );
  return <SessionCtx.Provider value={value}>{children}</SessionCtx.Provider>;
}

/** Как useSession, но без ошибки вне SessionProvider (уведомления, которые рисуются и в отдельных тестах). */
export function useSessionOptional(): Ctx | null {
  return useContext(SessionCtx);
}

/** Показывать ли служебное (roles.ts, isTeam). Экран без сеанса (отдельный показ) ничего не скрывает. */
export function useTeam(): boolean {
  const c = useContext(SessionCtx);
  return c === null || (c.state.status === "ready" && isTeam(c.state.me));
}

/** Приглашенный клиент (roles.ts, isSeat): ему не даем ссылок на то, что делает только владелец (Issue #2009). */
export function useSeat(): boolean {
  const c = useContext(SessionCtx);
  return c !== null && c.state.status === "ready" && isSeat(c.state.me);
}

/** Сайт отключен владельцем (решение 917): работа стоит, блоки «Обзора» ничего не просят и сроков не обещают (№1206, замечание 41). */
export function useSiteOff(): boolean {
  const c = useContext(SessionCtx);
  return c?.state.status === "ready" && Boolean(c.state.me.site && c.state.me.client.site_off);
}

export function useSession(): Ctx {
  const c = useContext(SessionCtx);
  if (!c) throw new Error("SessionProvider не подключен");
  return c;
}

/** Данные пользователя для экранов внутри RequireAuth. */
export function useMe(): Me {
  const { state } = useSession();
  if (state.status !== "ready") throw new Error("useMe вне авторизованной зоны");
  return state.me;
}

export function isAdmin(role: PlatformRole): boolean {
  return role === "admin" || role === "super_admin";
}

/** Явный переход на сайт. Корневой адрес при входе администратора может открыть управление. */
export function siteOverviewPath(me: Me) {
  return isAdmin(me.platform_role) && !me.support ? "/overview" : "/";
}

/** Сколько вход ждет переключения на выбранный сайт. */
const START_WAIT_MS = 15_000;

/** Вход не проверился. Без кабинета это не сбой: даем выйти, иначе человек застревает (Issue #1778). */
export function SessionError({ state, onRetry }: { state: { message: string; noCabinet?: boolean }; onRetry: () => void }) {
  const { logout } = useSession();
  if (!state.noCabinet) return <ErrorState title="Не удалось проверить вход" hint={state.message} onRetry={onRetry} />;
  return (
    <div className="stack">
      <ErrorState title="Кабинет для вас не открыт" hint={state.message} onRetry={onRetry} />
      <div><button type="button" className="btn primary" onClick={() => void logout().catch((e) => toast(errorText(e)))}>Выйти</button></div>
    </div>
  );
}

/** Пускает только со входом. Решение о правах всегда у сервера: это лишь удобство интерфейса. */
export function RequireAuth() {
  const { state, refresh, switchProject } = useSession();
  const [again, setAgain] = useState(false);
  const location = useLocation();
  const navigate = useNavigate();
  const ready = state.status === "ready";
  const lostLogin = state.status === "anon" && state.reason !== "logout";
  // Вход в управление не должен перехватывать прямую ссылку, выбор сайта или возврат после подтверждения.
  // Пока сервер ждет код, список сайтов пуст: страницу выбираем после кода, а экран кода стоит на любом адресе.
  const me = state.status === "ready" && !state.me.support && state.me.admin_mfa !== "verify" ? state.me : null;
  const chosen = me ? chosenStart(me) : undefined;
  const byRights = me ? staffStartPath(me) : null;
  const startPath = chosen?.to ?? byRights;
  const startSite = chosen?.site && chosen.site !== me?.client?.id ? chosen.site : null;
  const handled = useRef<string | null>(null);
  /** Переключение на сайт стартовой страницы, пока вход его ждет. */
  const opening = useRef<AbortController | null>(null);
  // Проект последнего ответа /api/me: при потере входа состояние его уже не помнит, а шаг мастера относится к нему (№1206).
  const clientId = state.status === "ready" ? (state.me.client?.id ?? null) : null;
  // Начальное значение читаем до первого ответа: 401 на перезагруженной странице стирает проект вкладки раньше эффекта ниже.
  const [openedIn] = useState(activeProject);
  const lastClient = useRef<string | null>(openedIn);
  if (clientId) lastClient.current = clientId;
  // Повторный вход из админки (решение 112): после возврата на «/» открываем ту страницу, откуда человек ушел.
  useEffect(() => {
    if (!ready || location.pathname !== "/") {
      handled.current = null;
      // ушли, не дождавшись сайта (вышел предел или «Назад»): под человеком на другом экране он уже не переключится
      opening.current?.abort();
      opening.current = null;
      return;
    }
    if (handled.current === location.key) return;
    if (startPath) handled.current = location.key;
    // После OAuth итог и шаг мастера читает обзор сайта. Передаем параметры до очистки адреса.
    const params = new URLSearchParams(location.search);
    if (startPath && (params.has("connected") || params.has("connect_error"))) {
      navigate({ pathname: "/overview", search: location.search }, { replace: true });
      return;
    }
    const back = takeReturn(sessionStorage, Date.now(), clientId);
    if (back) navigate(back, { replace: true });
    else if (startPath && startSite) {
      // на «/» только заставка: ответа нет слишком долго, открываем страницу по правам, уход с «/» отменит переключение
      const giveUp = new AbortController();
      opening.current = giveUp;
      const go = (to: string) => { if (opening.current === giveUp) navigate(to, { replace: true }); };
      const late = setTimeout(() => go(byRights ?? "/overview"), START_WAIT_MS);
      void switchProject(startSite, giveUp.signal).then(() => go(startPath), (e) => { toast(projectErrorText(e)); go(byRights ?? "/overview"); }).finally(() => clearTimeout(late));
    } else if (startPath) navigate(startPath, { replace: true });
  }, [ready, startPath, startSite, byRights, clientId, location.pathname, location.search, location.key, navigate, switchProject]);
  // Сеанс закончился посреди работы или страницу открыли без входа: после входа вернем на этот экран (Issue #575).
  // Сам выход человека ничего не запоминает.
  const here = location.pathname;
  const query = location.search;
  useEffect(() => {
    if (lostLogin) rememberReturn(here, sessionStorage, Date.now(), { search: query, project: lastClient.current });
  }, [lostLogin, here, query]);
  if (state.status === "loading" || (again && state.status === "error")) {
    return (
      <div className="login">
        <LoadingBlock rows={3} label="Проверяем вход" visible />
      </div>
    );
  }
  if (state.status === "error") {
    return (
      <div className="login">
        <SessionError state={state} onRetry={() => { setAgain(true); void refresh().finally(() => setAgain(false)); }} />
      </div>
    );
  }
  if (state.status === "anon") {
    // Сервер возвращает с Яндекса на «/?auth_error=<код>» (denied, signup_closed...): причину переносим на экран входа (Issue #573).
    const code = new URLSearchParams(location.search).get("auth_error");
    const to = code ? `/login?${new URLSearchParams({ auth_error: code.slice(0, 64) }).toString()}` : "/login";
    return <Navigate to={to} replace />;
  }
  // «Добавить аккаунт» через Яндекс новым человеком без отметки об оферте: прежний сеанс жив, причину показываем на экране входа.
  if (new URLSearchParams(location.search).get("auth_error") === "offer_required") return <Navigate to="/login?add=1&auth_error=offer_required" replace />;
  if (startPath && location.pathname === "/") return <LoadingBlock rows={2} />;
  return <Outlet />;
}

/** Раздел админки: пункты скрыты для клиентов, а сервер все равно проверяет роль на каждом запросе. */
export function RequireAdmin() {
  const me = useMe();
  if (!isAdmin(me.platform_role)) return <Navigate to="/" replace />;
  return <Outlet />;
}
