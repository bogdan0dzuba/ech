import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type TotpSetup, type TotpState } from "../api/types";
import { beginLogin } from "../auth/login";
import { clearReturn, rememberReturn } from "../auth/returnTo";
import { useSessionOptional } from "../auth/session";
import { Banner, ErrorState, LoadingBlock, PageHead, fmtDate } from "../ui/kit";
import {
  BLOCKED_TEXT,
  DISABLE_HINT,
  LOST_HINT,
  OFF_REAUTH,
  OFF_TEXT,
  RECOVERY_HINT,
  RECOVERY_TITLE,
  REAUTH_HINT,
  REAUTH_TEXT,
  SETUP_LATE,
  SETUP_WHY,
  VERIFY_HINT,
  VERIFY_TITLE,
  cleanCode,
  totpErrorText,
} from "./totpModel";

// Второй фактор админа (Issue #64, решение 93): добровольный. Ввод кода в новой сессии у подключивших, повторный ввод
// перед опасными действиями и экран «Защита входа» (подключить, заменить, отключить). Решение всегда у сервера.

/** Поле кода и кнопка. Код из приложения (6 цифр) или код восстановления (10 символов). */
export function CodeForm({ submit, label = "Код из приложения", button = "Подтвердить", autoFocus = true, context = "setup" }: { submit: (code: string) => Promise<void>; label?: string; button?: string; autoFocus?: boolean; context?: "setup" | "change" }) {
  const id = useId();
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);
  useEffect(() => () => void (alive.current = false), []);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    const value = cleanCode(code);
    if (!value) {
      setError("Введите код.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await submit(value);
      if (alive.current) setCode("");
    } catch (err) {
      if (alive.current) setError(totpErrorText(err, context));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  return (
    <form className="stack" onSubmit={(e) => void onSubmit(e)} noValidate>
      <div className="field">
        <label htmlFor={`${id}-code`}>{label}</label>
        <input
          id={`${id}-code`}
          className="input mono"
          autoComplete="one-time-code"
          maxLength={16}
          spellCheck={false}
          autoFocus={autoFocus}
          value={code}
          onChange={(e) => setCode(e.target.value)}
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? `${id}-err` : undefined}
        />
      </div>
      {error && (
        <span id={`${id}-err`} className="error-text" role="alert">
          {error}
        </span>
      )}
      <div className="row">
        <button type="submit" className="btn admin" disabled={busy}>
          {busy ? "Проверяем…" : button}
        </button>
      </div>
    </form>
  );
}

/** Ошибка действия: при 403 reauth_required (текст REAUTH_TEXT) вместо красной плашки поле ввода кода; после верного
 * кода ошибка снимается и действие можно повторить. */
export function ActionError({ error, onReauthDone }: { error: string | null; onReauthDone: () => void }) {
  if (!error) return null;
  if (error === REAUTH_TEXT) return <TotpReauth onDone={onReauthDone} />;
  return <Banner kind="crit">{error}</Banner>;
}

/** Плашка «подтвердите кодом» вместо «Войти заново»: ввод кода открывает окно изменений на 10 минут. У админа без
 * приложения (admin_mfa off) кода нет: окно изменений открывает новый вход. */
export function TotpReauth({ onDone, text = REAUTH_TEXT, hint = REAUTH_HINT, offText = OFF_REAUTH }: { onDone: () => void; text?: string; hint?: string; offText?: string }) {
  const api = useApi();
  const session = useSessionOptional();
  if (session?.state.status === "ready" && session.state.me.admin_mfa === "off") return <ReloginBanner text={offText} />;
  return (
    <Banner kind="admin">
      <b>{text}</b> {hint}
      <div style={{ marginTop: 10, maxWidth: 320 }}>
        <CodeForm
          autoFocus={false}
          submit={async (code) => {
            await api.totpVerify(code);
            onDone();
          }}
        />
      </div>
    </Banner>
  );
}

/** Новый вход (Яндекс ID): открывает окно изменений и первое подключение приложения на 10 минут. */
function ReloginBanner({ text }: { text: string }) {
  const api = useApi();
  const [error, setError] = useState<string | null>(null);
  return (
    <Banner kind="admin">
      <b>{text}</b>
      <div className="row" style={{ marginTop: 10 }}>
        <button
          className="btn admin sm"
          type="button"
          onClick={() => {
            setError(null);
            // вернуться после входа на эту же страницу, введенное сохраняется (решение 112)
            rememberReturn(window.location.pathname);
            beginLogin(api).catch((e: unknown) => {
              clearReturn();
              setError(totpErrorText(e));
            });
          }}
        >
          Войти заново
        </button>
      </div>
      {error && <span className="error-text">{error}</span>}
    </Banner>
  );
}

/** Коды восстановления: показываются один раз сразу после выдачи. */
function RecoveryCodes({ codes, onDone, doneLabel = "Коды сохранены" }: { codes: string[]; onDone: () => void; doneLabel?: string }) {
  return (
    <section className="card stack" aria-labelledby="totp-rec-h">
      <h2 id="totp-rec-h">{RECOVERY_TITLE}</h2>
      <p>{RECOVERY_HINT}</p>
      <ol className="mono" aria-label="Коды восстановления" style={{ columns: 2, margin: 0 }}>
        {codes.map((c) => (
          <li key={c}>{c}</li>
        ))}
      </ol>
      <div className="row">
        <button className="btn ghost sm" type="button" onClick={() => void navigator.clipboard?.writeText(codes.join("\n")).catch(() => {})}>
          Скопировать
        </button>
        <button className="btn admin" type="button" onClick={onDone}>
          {doneLabel}
        </button>
      </div>
    </section>
  );
}

/** QR и строка секрета для ручного ввода. QR рисуется как картинка: скрипты внутри SVG в img не выполняются. */
function SecretView({ setup }: { setup: TotpSetup }) {
  const groups = setup.secret.match(/.{1,4}/g)?.join(" ") ?? setup.secret;
  return (
    <div className="stack">
      <p>1. Откройте приложение на телефоне и отсканируйте QR-код.</p>
      {setup.qr_svg && (
        <img
          src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(setup.qr_svg)}`}
          alt="QR-код для приложения с кодами"
          width={200}
          height={200}
          style={{ imageRendering: "pixelated", background: "#fff" }}
        />
      )}
      <p>
        Не получается отсканировать: добавьте ключ вручную, тип «по времени».
        <br />
        <span className="mono" aria-label="Ключ для ручного ввода">
          {groups}
        </span>
      </p>
      <p>2. Введите код, который покажет приложение.</p>
    </div>
  );
}

/** Подключение или замена приложения: секрет, код из нового приложения, коды восстановления. */
export function SetupFlow({ onFinished, replacing = false, onReauth }: { onFinished: () => void; replacing?: boolean; onReauth?: () => void }) {
  const context = replacing ? "change" : "setup";
  const api = useApi();
  const [setup, setSetup] = useState<TotpSetup | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function start() {
    setBusy(true);
    setError(null);
    try {
      setSetup(await api.totpSetup());
    } catch (e) {
      setError(totpErrorText(e, context));
      if (e instanceof ApiRequestError && e.code === "reauth_required") onReauth?.();
    } finally {
      setBusy(false);
    }
  }

  if (codes) return <RecoveryCodes codes={codes} onDone={onFinished} />;
  if (!setup) {
    return (
      <div className="stack">
        {error && <Banner kind="crit">{error}</Banner>}
        <div className="row">
          <button className="btn admin" onClick={() => void start()} disabled={busy}>
            {busy ? "Готовим…" : replacing ? "Подключить новое приложение" : "Начать подключение"}
          </button>
        </div>
      </div>
    );
  }
  return (
    <div className="stack">
      <SecretView setup={setup} />
      <CodeForm
        label="Код из нового приложения"
        button="Подключить"
        submit={async (code) => {
          try {
            setCodes(await api.totpConfirm(code));
          } catch (e) {
            if (e instanceof ApiRequestError && (e.code === "setup_expired" || e.code === "no_pending_setup")) setSetup(null);
            if (e instanceof ApiRequestError && e.code === "reauth_required") {
              // окно закрылось между шагами: состояние перечитывается, появится кнопка входа или плашка кода
              setSetup(null);
              setError(totpErrorText(e, context));
              onReauth?.();
              return;
            }
            throw e;
          }
        }}
      />
    </div>
  );
}

/** Экран вместо админки у админа с подключенным приложением, пока в этой сессии не введен код. */
export function TotpGate() {
  const api = useApi();
  const session = useSessionOptional();
  const done = useCallback(() => void session?.refreshQuiet(), [session]);
  return (
    <div className="stack-lg" style={{ maxWidth: 560 }}>
      <PageHead title={VERIFY_TITLE} sub={VERIFY_HINT} />
      <section className="card stack">
        <CodeForm
          label="Код из приложения или код восстановления"
          button="Войти в админку"
          submit={async (code) => {
            await api.totpVerify(code);
            done();
          }}
        />
        <p className="muted">{LOST_HINT}</p>
      </section>
    </div>
  );
}

/** «Защита входа»: состояние, новые коды восстановления, замена приложения. Изменения после свежего кода. */
export function Security() {
  const api = useApi();
  const [state, setState] = useState<TotpState | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const [replacing, setReplacing] = useState(false);
  const [disabling, setDisabling] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const session = useSessionOptional();

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      setState(await api.totpState());
    } catch (e) {
      setLoadError(totpErrorText(e));
    }
  }, [api]);
  useEffect(() => void load(), [load]);

  // окно изменений закрывается само: перерисовка раз в 15 секунд, как у плашек других разделов
  const [, setTick] = useState(0);
  useEffect(() => {
    const t = window.setInterval(() => setTick((x) => x + 1), 15_000);
    return () => window.clearInterval(t);
  }, []);
  const fresh = state?.fresh_until ? Date.parse(state.fresh_until) > Date.now() : false;

  async function regenerate() {
    setBusy(true);
    setError(null);
    try {
      setCodes(await api.totpRecovery());
    } catch (e) {
      setError(totpErrorText(e, "change"));
      void load();
    } finally {
      setBusy(false);
    }
  }

  const head = <PageHead title="Защита входа" sub="Второй фактор для входа в админку: код из приложения на телефоне. Добровольный, рекомендуем включить." />;
  if (loadError) {
    return (
      <div className="stack-lg">
        {head}
        <ErrorState title="Не удалось загрузить" hint={loadError} onRetry={() => void load()} />
      </div>
    );
  }
  if (!state) return <LoadingBlock rows={3} />;
  if (codes) {
    return (
      <div className="stack-lg">
        {head}
        <RecoveryCodes
          codes={codes}
          doneLabel="Готово"
          onDone={() => {
            setCodes(null);
            void load();
          }}
        />
      </div>
    );
  }
  if (!state.enrolled) {
    // второй фактор добровольный (решение 93): подключить можно в первые 10 минут после входа
    return (
      <div className="stack-lg">
        {head}
        <section className="card stack" aria-labelledby="sec-h">
          <h2 id="sec-h">Приложение с кодами</h2>
          <p>{OFF_TEXT}</p>
          <p className="muted">{SETUP_WHY}</p>
          {state.setup_allowed ? (
            <SetupFlow
              onReauth={() => void load()}
              onFinished={() => {
                void session?.refreshQuiet();
                void load();
              }}
            />
          ) : (
            <ReloginBanner text={SETUP_LATE} />
          )}
        </section>
      </div>
    );
  }
  return (
    <div className="stack-lg">
      {head}
      {state.blocked && <Banner kind="crit">{BLOCKED_TEXT}</Banner>}
      {!fresh && !state.blocked && <TotpReauth onDone={() => void load()} text="Чтобы менять защиту входа, подтвердите вход кодом." />}
      <section className="card stack" aria-labelledby="sec-h">
        <h2 id="sec-h">Приложение с кодами</h2>
        <p>
          {`Подключено${state.confirmed_at ? ` ${fmtDate(state.confirmed_at)}` : ""}.`} Осталось кодов восстановления: <b>{state.recovery_left}</b>.
        </p>
        {state.recovery_left <= 3 && <Banner kind="warn">Кодов восстановления мало. Выпустите новый набор.</Banner>}
        {error && <Banner kind="crit">{error}</Banner>}
        {replacing ? (
          <SetupFlow
            replacing
            onReauth={() => void load()}
            onFinished={() => {
              setReplacing(false);
              void load();
            }}
          />
        ) : disabling ? (
          <div className="stack">
            <p>{DISABLE_HINT}</p>
            <div style={{ maxWidth: 320 }}>
              <CodeForm
                label="Код из приложения или код восстановления"
                button="Отключить приложение"
                context="change"
                submit={async (code) => {
                  await api.totpDisable(code);
                  setDisabling(false);
                  await session?.refreshQuiet();
                  await load();
                }}
              />
            </div>
            <div className="row">
              <button className="btn ghost sm" type="button" onClick={() => setDisabling(false)}>
                Отмена
              </button>
            </div>
          </div>
        ) : (
          <div className="row">
            <button className="btn admin sm" disabled={!fresh || busy} onClick={() => void regenerate()}>
              Новые коды восстановления
            </button>
            <button className="btn sm" disabled={!fresh} onClick={() => setReplacing(true)}>
              Сменить приложение
            </button>
            <button className="btn ghost sm" disabled={state.blocked} onClick={() => setDisabling(true)}>
              Отключить
            </button>
          </div>
        )}
        <p className="muted">{LOST_HINT}</p>
      </section>
    </div>
  );
}
