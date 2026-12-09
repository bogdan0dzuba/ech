import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { Navigate, Outlet } from "react-router-dom";
import { useApi } from "../api/context";
import { onUnauthorized } from "../api/events";
import type { Me, PlatformRole } from "../api/types";
import { ErrorState, LoadingBlock } from "../ui/kit";
import { errorText } from "../errors";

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
}
const SessionCtx = createContext<Ctx | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const api = useApi();
  const [state, setState] = useState<SessionState>({ status: "loading" });

  const refresh = useCallback(async () => {
    try {
      const me = await api.me();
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
      if (me) setState({ status: "ready", me });
    } catch {
      // экран остается прежним
    }
  }, [api]);

  // Выход считается выполненным, только когда сервер закрыл сессию. Иначе cookie жива, а экран врет.
  const logout = useCallback(async () => {
    await api.logout();
    setState({ status: "anon" });
  }, [api]);

  useEffect(() => onUnauthorized(() => setState({ status: "anon" })), []);

  const value = useMemo(() => ({ state, refresh, refreshQuiet, logout }), [state, refresh, refreshQuiet, logout]);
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
