import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { Navigate, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useApi } from "../api/context";
import { onProjectLost, onUnauthorized } from "../api/events";
import { setActiveProject } from "../api/project";
import type { Me, PlatformRole, Project, ProjectInput } from "../api/types";
import { ErrorState, LoadingBlock } from "../ui/kit";
import { errorText } from "../errors";
import { clearReturn, takeReturn } from "./returnTo";

type SessionState =
  | { status: "loading" }
  | { status: "anon" }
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

/** Проект вкладки совпадает с тем, что назвал сервер; в режиме «поддержка» проекта вкладки нет (заголовок игнорируется). */
function remember(me: Me | null) {
  setActiveProject(me && !me.support ? me.client.id : null);
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const api = useApi();
  const [state, setState] = useState<SessionState>({ status: "loading" });

  const refresh = useCallback(async () => {
    try {
      const me = await api.me();
      remember(me);
      setState(me ? { status: "ready", me } : { status: "anon" });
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
    setActiveProject(null);
    setState({ status: "anon" });
  }, [api]);

  const switchProject = useCallback(
    async (id: string) => {
      await api.selectProject(id);
      setActiveProject(id);
      await refresh();
    },
    [api, refresh],
  );
  const addProject = useCallback(
    async (input: ProjectInput) => {
      const project = await api.createProject(input);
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
        setState({ status: "anon" });
      }),
    [],
  );
  // Проект вкладки пропал у человека: забыт в клиенте API, сервер назовет доступный
  useEffect(() => onProjectLost(() => void refreshQuiet()), [refreshQuiet]);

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
  // Повторный вход из админки (решение 112): после возврата на «/» открываем ту страницу, откуда человек ушел.
  useEffect(() => {
    if (!ready || location.pathname !== "/") return;
    const back = takeReturn();
    if (back) navigate(back, { replace: true });
  }, [ready, location.pathname, navigate]);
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
  if (state.status === "anon") return <Navigate to="/login" replace />;
  return <Outlet />;
}

/** Раздел админки: пункты скрыты для клиентов, а сервер все равно проверяет роль на каждом запросе. */
export function RequireAdmin() {
  const me = useMe();
  if (!isAdmin(me.platform_role)) return <Navigate to="/" replace />;
  return <Outlet />;
}
