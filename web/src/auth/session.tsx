import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Navigate, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useApi } from "../api/context";
import { onProjectLost, onUnauthorized } from "../api/events";
import { expectedAccount, onAccountChanged, onOtherTabAccountChange, setExpectedAccount } from "../api/account";
import { leaveAccount, pageNav } from "./accountSwitch";
import { setActiveProject, settleBeforeProjectSwitch } from "../api/project";
import type { Me, PlatformRole, Project, ProjectInput } from "../api/types";
import { ErrorState, LoadingBlock } from "../ui/kit";
import { hasSection } from "../roles";
import { errorText } from "../errors";
import { clearDiscoverCache } from "../discoverCache";
import { clearBriefDrafts, pruneBriefDrafts } from "../briefDrafts";
import { clearReturn, rememberReturn, takeReturn } from "./returnTo";

type SessionState =
  | { status: "loading" }
  /** reason: expired, сервер ответил 401, пока человек работал (Issue #575); logout, человек вышел сам. Нет причины: пришел без входа. */
  | { status: "anon"; reason?: "expired" | "logout" }
  | { status: "error"; message: string }
  | { status: "ready"; me: Me };

interface Ctx {
  state: SessionState;
  refresh: () => Promise<void>;
  /** Перечитать /api/me без смены экрана: сбой и пустой ответ ничего не меняют (выход заметит следующий запрос). */
  refreshQuiet: () => Promise<void>;
  /** Бросает ошибку, если сервер не закрыл сессию. */
  logout: () => Promise<void>;
  /** Выйти из всех аккаунтов этого браузера (общий компьютер). Бросает ошибку, если сервер не ответил. */
  logoutBrowser: () => Promise<void>;
  /** Сменить аккаунт без повторного входа (docs/ACCOUNT-SWITCH.md): кабинет загружается заново под другим человеком. */
  switchAccount: (key: string) => Promise<void>;
  /** Выбрать проект (решение 107): сервер запоминает выбор для браузера, вкладка шлет его заголовком; экраны перечитываются. */
  switchProject: (id: string) => Promise<void>;
  /** Создать проект и сразу выбрать его. Ошибки сервера (project_limit, project_exists, bad_name, bad_url) пробрасываются. */
  addProject: (input: ProjectInput) => Promise<Project>;
  /** Переименовать проект (только владелец проекта). */
  renameProject: (id: string, name: string) => Promise<void>;
}
const SessionCtx = createContext<Ctx | null>(null);

/** Проект вкладки совпадает с тем, что назвал сервер; в режиме «поддержка» проекта вкладки нет (заголовок игнорируется).
 * Несохраненные правки анкеты другого человека, вошедшего раньше в этой вкладке, не храним (Issue #694). */
function remember(me: Me | null) {
  setActiveProject(me && !me.support ? me.client.id : null);
  setExpectedAccount(me?.user?.id ?? null); // заголовок аккаунта вкладки: смена в другой вкладке даст 409 и перезагрузку
  if (me?.user?.id) pruneBriefDrafts(me.user.id);
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const api = useApi();
  const [state, setState] = useState<SessionState>({ status: "loading" });

  const refresh = useCallback(async () => {
    try {
      const me = await api.me();
      remember(me);
      // Причину прежнего «не вошли» (сеанс закончился) обновление не стирает
      setState((s) => (me ? { status: "ready", me } : s.status === "anon" ? s : { status: "anon" }));
    } catch (e) {
      setState({ status: "error", message: errorText(e) });
    }
  }, [api]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const refreshQuiet = useCallback(async () => {
    try {
      const me = await api.me();
      if (me) {
        remember(me);
        setState({ status: "ready", me });
      }
    } catch {
      // экран остается прежним
    }
  }, [api]);

  // Выход считается выполненным, только когда сервер закрыл сессию. Иначе cookie жива, а экран врет.
  const logout = useCallback(async () => {
    await api.logout();
    clearReturn();
    clearDiscoverCache();
    clearBriefDrafts();
    setActiveProject(null);
    setExpectedAccount(null);
    setState({ status: "anon", reason: "logout" });
  }, [api]);

  const logoutBrowser = useCallback(async () => {
    await api.logoutBrowser();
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

  const switchProject = useCallback(
    async (id: string) => {
      await settleBeforeProjectSwitch(); // несохраненные правки уходят в прежний проект
      await api.selectProject(id);
      setActiveProject(id);
      await refresh();
    },
    [api, refresh],
  );
  const addProject = useCallback(
    async (input: ProjectInput) => {
      const project = await api.createProject(input);
      await settleBeforeProjectSwitch();
      setActiveProject(project.id);
      await refresh();
      return project;
    },
    [api, refresh],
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
        clearDiscoverCache();
        // Был вход, и сервер перестал его признавать: сеанс закончился. На экране входа скажем об этом (Issue #575).
        setState((s) => (s.status === "ready" ? { status: "anon", reason: "expired" } : s.status === "anon" ? s : { status: "anon" }));
      }),
    [],
  );
  // Проект вкладки пропал у человека: забыт в клиенте API, сервер назовет доступный
  useEffect(() => onProjectLost(() => void refreshQuiet()), [refreshQuiet]);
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

/** Пускает только со входом. Решение о правах всегда у сервера: это лишь удобство интерфейса. */
export function RequireAuth() {
  const { state, refresh } = useSession();
  const location = useLocation();
  const navigate = useNavigate();
  const ready = state.status === "ready";
  const lostLogin = state.status === "anon" && state.reason !== "logout";
  // Вход в управление не должен перехватывать прямую ссылку, выбор сайта или возврат после подтверждения.
  const business = state.status === "ready" && !state.me.support &&
    (hasSection(state.me, "finance") || hasSection(state.me, "clients") || hasSection(state.me, "leads"));
  const handled = useRef<string | null>(null);
  // Повторный вход из админки (решение 112): после возврата на «/» открываем ту страницу, откуда человек ушел.
  useEffect(() => {
    if (!ready || location.pathname !== "/") {
      handled.current = null;
      return;
    }
    if (handled.current === location.key) return;
    if (business) handled.current = location.key;
    // После OAuth итог и шаг мастера читает обзор сайта. Передаем параметры до очистки адреса.
    const params = new URLSearchParams(location.search);
    if (business && (params.has("connected") || params.has("connect_error"))) {
      navigate({ pathname: "/overview", search: location.search }, { replace: true });
      return;
    }
    const back = takeReturn();
    if (back) navigate(back, { replace: true });
    else if (business) navigate("/admin/overview", { replace: true });
  }, [ready, business, location.pathname, location.search, location.key, navigate]);
  // Сеанс закончился посреди работы или страницу открыли без входа: после входа вернем на этот экран (Issue #575).
  // Сам выход человека ничего не запоминает.
  const here = location.pathname;
  useEffect(() => {
    if (lostLogin) rememberReturn(here);
  }, [lostLogin, here]);
  if (state.status === "loading") {
    return (
      <div className="login">
        <LoadingBlock rows={3} label="Проверяем вход" />
      </div>
    );
  }
  if (state.status === "error") {
    return (
      <div className="login">
        <ErrorState title="Не удалось проверить вход" hint={state.message} onRetry={() => void refresh()} />
      </div>
    );
  }
  if (state.status === "anon") {
    // Сервер возвращает с Яндекса на «/?auth_error=<код>» (denied, signup_closed...): причину переносим на экран входа (Issue #573).
    const code = new URLSearchParams(location.search).get("auth_error");
    const to = code ? `/login?${new URLSearchParams({ auth_error: code.slice(0, 64) }).toString()}` : "/login";
    return <Navigate to={to} replace />;
  }
  if (business && location.pathname === "/") return <LoadingBlock rows={2} />;
  return <Outlet />;
}

/** Раздел админки: пункты скрыты для клиентов, а сервер все равно проверяет роль на каждом запросе. */
export function RequireAdmin() {
  const me = useMe();
  if (!isAdmin(me.platform_role)) return <Navigate to="/" replace />;
  return <Outlet />;
}
