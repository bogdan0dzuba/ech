import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { BRAND } from "../brand";
import { withContact } from "./contact";

export type Tone = "ok" | "warn" | "crit" | "accent";

export function plural(n: number, one: string, few: string, many: string) {
  const a = Math.abs(n) % 100;
  const b = a % 10;
  const w = a > 10 && a < 20 ? many : b > 1 && b < 5 ? few : b === 1 ? one : many;
  return `${n} ${w}`;
}

/**
 * Текст как предложение: с точкой в конце и с заглавной буквы, если он начинается с русского слова. Для причин с сервера
 * внутри наших фраз (Issue #569). Латиницу не трогаем: «robots.txt» не становится «Robots.txt».
 */
export function sentence(text: string): string {
  const t = text.trim();
  if (!t) return t;
  const head = /^[а-яё]/.test(t) ? t[0].toUpperCase() + t.slice(1) : t;
  return /[.!?]$/.test(head) ? head : `${head}.`;
}

/** Дата ISO в вид 08.12.2026. Нет данных = «нет данных», не ноль и не пусто. */
export function fmtDate(iso: string | null | undefined) {
  if (!iso) return "нет данных";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "нет данных";
  return d.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", timeZone: "Europe/Moscow" });
}

export function DemoTag({ label = "Демо" }: { label?: string }) {
  return (
    <span className="demo-tag" title="Демонстрационные данные, не реальные">
      {label}
    </span>
  );
}

export function Badge({ tone, children, plain }: { tone?: Tone; children: ReactNode; plain?: boolean }) {
  return <span className={`badge ${tone ?? ""} ${plain ? "plain" : ""}`}>{children}</span>;
}

export function LogoMark() {
  return (
    <svg className="logo-mark" viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="5" cy="12" r="2.6" fill="var(--logo-a, var(--accent))" />
      <path d="M10 6.5a8 8 0 0 1 0 11" fill="none" stroke="var(--logo-a, var(--accent))" strokeWidth="2.2" strokeLinecap="round" />
      <path d="M15 3.5a12.5 12.5 0 0 1 0 17" fill="none" stroke="var(--logo-b, var(--fg))" strokeWidth="2.2" strokeLinecap="round" opacity=".55" />
    </svg>
  );
}

export function Logo({ to = "/" }: { to?: string }) {
  return (
    <Link to={to} className="logo" aria-label={`${BRAND}, на главную`}>
      <LogoMark />
      {BRAND}
    </Link>
  );
}

export function Skeleton({ h = 16, w = "100%" }: { h?: number; w?: number | string }) {
  return <div className="skel" style={{ height: h, width: w }} aria-hidden="true" />;
}

/** visible: подпись видна всем. Нужна там, где кроме заставки на экране ничего нет: бледные полоски выглядят пустой страницей. */
export function LoadingBlock({ rows = 4, label = "Загружаем", visible = false }: { rows?: number; label?: string; visible?: boolean }) {
  return (
    <div className="card stack" role="status" aria-busy="true" aria-label={label}>
      {visible && <p>{label}…</p>}
      <Skeleton h={20} w="40%" />
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} h={14} w={`${90 - i * 12}%`} />
      ))}
    </div>
  );
}

export function EmptyState({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="state" role="status">
      <h3>{title}</h3>
      {children && <p className="muted">{withContact(children)}</p>}
      {action}
    </div>
  );
}

export function ErrorState({ title, hint, onRetry }: { title: string; hint?: string; onRetry?: () => void }) {
  return (
    <div className="state error" role="alert">
      <h3>{title}</h3>
      {hint && <p>{withContact(hint)}</p>}
      {onRetry && (
        <button className="btn" onClick={onRetry}>
          Повторить
        </button>
      )}
    </div>
  );
}

export function Banner({ kind = "info", children }: { kind?: "info" | "warn" | "crit" | "demo" | "admin"; children: ReactNode }) {
  return (
    <div className={`banner ${kind}`} role={kind === "crit" ? "alert" : undefined}>
      <span>{withContact(children)}</span>
    </div>
  );
}

/**
 * Экран открыт вкладкой внутри общей страницы (например «Ключи и боты»): заголовок страницы и вкладки рисует обертка.
 * Тогда PageHead экрана не повторяет название вкладки крупно: заголовок остается только для чтения с экрана.
 */
export const InTabs = createContext(false);

export function PageHead({ title, sub, children }: { title: string; sub?: ReactNode; children?: ReactNode }) {
  const inTabs = useContext(InTabs);
  return (
    <div className="page-head">
      <div>
        {inTabs ? <h2 className="sr-only">{title}</h2> : <h1>{title}</h1>}
        {sub && <p>{sub}</p>}
      </div>
      {children && <div className="row">{children}</div>}
    </div>
  );
}

let toastSetter: ((s: string | null) => void) | null = null;
export function toast(msg: string) {
  toastSetter?.(msg);
}
export function ToastHost() {
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => {
    toastSetter = setMsg;
    return () => {
      toastSetter = null;
    };
  }, []);
  useEffect(() => {
    if (!msg) return;
    const t = setTimeout(() => setMsg(null), 2600);
    return () => clearTimeout(t);
  }, [msg]);
  return msg ? (
    <div className="toast" role="status">
      {msg}
    </div>
  ) : null;
}

export type Async<T> = { status: "loading" } | { status: "error"; error: Error } | { status: "ready"; data: T };

/** Загрузка с повтором. fn берется из ref-замыкания: зависимости задает вызывающий. */
export function useAsync<T>(fn: () => Promise<T>, deps: unknown[]): Async<T> & { retry: () => void; reload: () => void } {
  const [state, setState] = useState<Async<T>>({ status: "loading" });
  const [n, setN] = useState(0);
  useEffect(() => {
    let alive = true;
    setState({ status: "loading" });
    fn().then(
      (data) => alive && setState({ status: "ready", data }),
      (error) => alive && setState({ status: "error", error }),
    );
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, n]);
  const retry = useCallback(() => setN((x) => x + 1), []);
  return { ...state, retry, reload: retry };
}
