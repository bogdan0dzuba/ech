import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Navigate, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useApi } from "../api/context";
import { onProjectChanged, onProjectLost, onUnauthorized } from "../api/events";
import { setActiveProject, setTabView } from "../api/project";
import type { Me, PlatformRole, Project, ProjectInput } from "../api/types";
import { ErrorState, LoadingBlock } from "../ui/kit";
import { errorText } from "../errors";
import { clearDiscoverCache } from "../discoverCache";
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
  /** Выбрать проект (решение 107): сервер запоминает выбор для браузера, вкладка шлет его заголовком; экраны перечитываются. */
  switchProject: (id: string) => Promise<void>;
  /** Создать проект и сразу выбрать его. Ошибки сервера (project_limit, project_exists, bad_name, bad_url) пробрасываются. */
  addProject: (input: ProjectInput) => Promise<Project>;
  /** Переименовать проект (только владелец проекта). */
  renameProject: (id: string, name: string) => Promise<void>;
}
const SessionCtx = createContext<Ctx | null>(null);

/**
 * Проект вкладки совпадает с тем, что назвал сервер; в режиме «поддержка» проекта вкладки нет (заголовок другого
 * проекта сервер отклоняет 409 project_mismatch, кроме /api/me; решение 158).
 * Вместе с ним запоминается, что показывает вкладка: клиент API сверяет с этим каждый ответ (A10-01, Issue #623).
 */
function remember(me: Me | null) {
  setActiveProject(me && !me.support ? me.client.id : null);
  setTabView(me ? { client: me.client.id, support: Boolean(me.support) } : null);
}

/** Самая большая задержка setTimeout; больше браузер считает нулем. */
const MAX_DELAY = 2 ** 31 - 1;

export function SessionProvider({ children }: { children: ReactNode }) {
  const api = useApi();
  const [state, setState] = useState<SessionState>({ status: "loading" });

  // Проект вкладки и сверка ответов меняются в той же отрисовке, что и экраны (A10-07, Issue #623): пока на странице
  // экран прежнего проекта, его запросы идут с прежним заголовком, а экраны нового проекта монтируются уже с новым.
  useLayoutEffect(() => {
    if (state.status === "ready") remember(state.me);
    else if (state.status === "anon") remember(null);
  }, [state]);

  /** project: прочитать /api/me сразу с этим проектом, не трогая проект вкладки до ответа (переключение, A10-07). */
  const load = useCallback(
    async (project?: string) => {
      try {
        const me = await api.me(project);
        // Причину прежнего «не вошли» (сеанс закончился) обновление не стирает
        setState((s) => (me ? { status: "ready", me } : s.status === "anon" ? s : { status: "anon" }));
      } catch (e) {
        setState({ status: "error", message: errorText(e) });
      }
    },
    [api],
  );
  const refresh = useCallback(() => load(), [load]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // Несколько экранов могут одновременно получить ответ «не тот проект»: /api/me перечитывается один раз.
  const quiet = useRef<Promise<void> | null>(null);
  const refreshQuiet = useCallback(() => {
    if (quiet.current) return quiet.current;
    const run = (async () => {
      try {
        const me = await api.me();
        if (me) setState({ status: "ready", me });
      } catch {
        // экран остается прежним
      } finally {
        quiet.current = null;
      }
    })();
    quiet.current = run;
    return run;
  }, [api]);

  // Выход считается выполненным, только когда сервер закрыл сессию. Иначе cookie жива, а экран врет.
  const logout = useCallback(async () => {
    await api.logout();
    clearReturn();
    clearDiscoverCache();
    setActiveProject(null);
    setState({ status: "anon", reason: "logout" });
  }, [api]);

  // Сначала данные нового проекта, потом одним шагом смена проекта вкладки и экранов (A10-07, Issue #623): до ответа
  // /api/me экран прежнего проекта пишет в прежний проект, а не в новый.
  const switchProject = useCallback(
    async (id: string) => {
      await api.selectProject(id);
      await load(id);
    },
    [api, load],
  );
  const addProject = useCallback(
    async (input: ProjectInput) => {
      const project = await api.createProject(input);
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
  // Конец режима поддержки по сроку (A10-01, Issue #623): вкладка сама перечитывает /api/me и уходит из чужого кабинета
  const supportUntil = state.status === "ready" ? (state.me.support?.expires_at ?? null) : null;
  useEffect(() => {
    if (!supportUntil) return;
    const at = new Date(supportUntil).getTime();
    if (!Number.isFinite(at)) return;
    const t = setTimeout(() => void refreshQuiet(), Math.min(MAX_DELAY, Math.max(0, at - Date.now()) + 1000));
    return () => clearTimeout(t);
  }, [supportUntil, refreshQuiet]);

  const value = useMemo(
    () => ({ state, refresh, refreshQuiet, logout, switchProject, addProject, renameProject }),
    [state, refresh, refreshQuiet, logout, switchProject, addProject, renameProject],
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

/** Пускает только со входом. Решение о правах всегда у сервера: это лишь удобство интерфейса. */
export function RequireAuth() {
  const { state, refresh } = useSession();
  const location = useLocation();
  const navigate = useNavigate();
  const ready = state.status === "ready";
  const lostLogin = state.status === "anon" && state.reason !== "logout";
  // Повторный вход из админки (решение 112): после возврата на «/» открываем ту страницу, откуда человек ушел.
  useEffect(() => {
    if (!ready || location.pathname !== "/") return;
    const back = takeReturn();
    if (back) navigate(back, { replace: true });
  }, [ready, location.pathname, navigate]);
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
  return <Outlet />;
}

/** Раздел админки: пункты скрыты для клиентов, а сервер все равно проверяет роль на каждом запросе. */
export function RequireAdmin() {
  const me = useMe();
  if (!isAdmin(me.platform_role)) return <Navigate to="/" replace />;
  return <Outlet />;
}
