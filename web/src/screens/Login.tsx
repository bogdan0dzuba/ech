import { useEffect, useState } from "react";
import { Navigate, useSearchParams } from "react-router-dom";
import { IS_MOCK } from "../api";
import { useApi } from "../api/context";
import type { AuthMethods } from "../api/types";
import { EmailCodeForm } from "../auth/EmailCodeForm";
import { PasswordLoginForm } from "../auth/PasswordLoginForm";
import { useSession } from "../auth/session";
import { BRAND } from "../brand";
import { LEGAL } from "../config";
import { beginLogin } from "../auth/login";
import { authErrorText, errorText } from "../errors";
import { Banner, DemoTag, LoadingBlock, LogoMark } from "../ui/kit";

type Mode = "password" | "code" | "register" | "forgot";
const TABS: { mode: Mode; label: string }[] = [
  { mode: "password", label: "Пароль" },
  { mode: "code", label: "Код из письма" },
  { mode: "register", label: "Регистрация" },
];

export default function Login() {
  const api = useApi();
  const { state, refresh } = useSession();
  const [params] = useSearchParams();
  const [consent, setConsent] = useState(false);
  const [touched, setTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  const [mode, setMode] = useState<Mode>("password");
  const error = authErrorText(params.get("auth_error"));
  // null: ответа еще нет. Пока его нет и при ошибке сети показываем только Яндекс.
  const [methods, setMethods] = useState<AuthMethods | null>(null);
  useEffect(() => {
    let alive = true;
    api
      .authMethods()
      .then((m) => alive && setMethods(m))
      .catch(() => alive && setMethods({ yandex: true, email: false, password: false }));
    return () => {
      alive = false;
    };
  }, [api]);
  const emailOn = methods?.email === true;
  // Пароль работает рядом с кодом, а не вместо него. Нет поля password в ответе: формы пароля нет.
  const passwordOn = emailOn && methods?.password === true;
  const shown: Mode = passwordOn ? mode : "code";

  if (state.status === "ready") return <Navigate to="/" replace />;
  if (state.status === "loading") {
    return (
      <main className="login">
        <LoadingBlock rows={3} label="Проверяем вход" />
      </main>
    );
  }

  const go = async () => {
    if (!needConsent()) return;
    setBusy(true);
    setStartError(null);
    try {
      // Сервер проверяет согласие, ставит cookie состояния и отдает адрес Яндекса.
      await beginLogin(api);
    } catch (e) {
      setStartError(errorText(e));
      setBusy(false);
    }
  };

  // Согласие одно на оба способа входа.
  const needConsent = () => {
    if (consent) return true;
    setTouched(true);
    return false;
  };

  return (
    <main className="login">
      <div className="card login-card">
        <div className="row" style={{ gap: 10 }}>
          <LogoMark />
          <b style={{ fontSize: 18 }}>{BRAND}</b>
          {IS_MOCK && <DemoTag label="Демо-режим" />}
        </div>
        <div className="stack" style={{ gap: 8 }}>
          <h1>Вход в кабинет</h1>
          {passwordOn ? (
            <p className="muted">Войдите через Яндекс ID, по почте и паролю или по коду из письма.</p>
          ) : emailOn ? (
            <p className="muted">Войдите через Яндекс ID или по коду из письма. Пароль не нужен.</p>
          ) : (
            <p className="muted">Один вход через Яндекс ID. Пароль не нужен. Тот же вход дает нам доступ на чтение к вашим Метрике и Вебмастеру.</p>
          )}
        </div>
        {error && <Banner kind="crit">{error}</Banner>}
        {startError && <Banner kind="crit">{startError}</Banner>}
        <label className="check-row">
          <input
            type="checkbox"
            checked={consent}
            onChange={(e) => setConsent(e.target.checked)}
            aria-describedby={touched && !consent ? "consent-err" : undefined}
          />
          <span>
            Согласен на обработку персональных данных по{" "}
            <a href={LEGAL.policyUrl} target="_blank" rel="noopener noreferrer">
              политике конфиденциальности
            </a>
            {LEGAL.offerUrl ? (
              <>
                {" "}
                и принимаю{" "}
                <a href={LEGAL.offerUrl} target="_blank" rel="noopener noreferrer">
                  оферту
                </a>
              </>
            ) : null}
            .
          </span>
        </label>
        {touched && !consent && (
          <p id="consent-err" className="error-text" role="alert">
            Без согласия войти нельзя.
          </p>
        )}
        <button className="btn yandex lg" onClick={() => void go()} disabled={busy}>
          {busy ? "Переходим в Яндекс…" : "Войти через Яндекс ID"}
        </button>
        {emailOn && (
          <>
            <div className="row" style={{ gap: 12 }} role="separator" aria-label="или по почте">
              <hr style={{ flex: 1, border: 0, borderTop: "1px solid var(--line)" }} />
              <span className="small muted">или по почте</span>
              <hr style={{ flex: 1, border: 0, borderTop: "1px solid var(--line)" }} />
            </div>
            {passwordOn && shown !== "forgot" && (
              <div className="row" role="tablist" aria-label="Способ входа по почте" style={{ gap: 6 }}>
                {TABS.map((t) => (
                  <button key={t.mode} type="button" role="tab" aria-selected={shown === t.mode} className={`btn sm ${shown === t.mode ? "primary" : "ghost"}`} onClick={() => setMode(t.mode)}>
                    {t.label}
                  </button>
                ))}
              </div>
            )}
            {shown === "forgot" && (
              <div className="row-between">
                <b>Восстановление пароля</b>
                <button className="btn ghost sm" type="button" onClick={() => setMode("password")}>
                  Назад ко входу
                </button>
              </div>
            )}
            {shown === "password" && (
              <PasswordLoginForm
                key="password"
                idp="pw"
                beforeStart={needConsent}
                onLogin={async (email, password) => {
                  await api.passwordLogin(email, password);
                  await refresh();
                }}
              >
                <div className="row small" style={{ gap: 16 }}>
                  <button className="btn ghost sm" type="button" onClick={() => setMode("forgot")}>
                    Забыли пароль?
                  </button>
                  <button className="btn ghost sm" type="button" onClick={() => setMode("code")}>
                    Войти по коду из письма
                  </button>
                  <button className="btn ghost sm" type="button" onClick={() => setMode("register")}>
                    Зарегистрироваться
                  </button>
                </div>
              </PasswordLoginForm>
            )}
            {shown !== "password" && (
              <EmailCodeForm
                key={shown}
                idp={shown}
                startLabel="Получить код"
                submitLabel={shown === "register" ? "Создать аккаунт и войти" : shown === "forgot" ? "Сменить пароль и войти" : "Войти"}
                beforeStart={needConsent}
                withPassword={shown === "register" || shown === "forgot"}
                passwordLabel={shown === "forgot" ? "Новый пароль" : "Пароль"}
                onStart={(email, password) => (password === undefined ? api.startEmailLogin(email) : api.startEmailLogin(email, password))}
                onVerify={async (code) => {
                  await api.verifyEmailLogin(code);
                  // Сервер поставил cookie сессии: перечитываем сессию, дальше экран сам уводит на главную.
                  await refresh();
                }}
              >
                {shown === "forgot" && <p className="small muted">Пароль сменится после ввода кода из письма. Другие устройства выйдут из кабинета.</p>}
                {shown === "register" && <p className="small muted">Пароль сохранится после ввода кода из письма. Потом можно входить и по паролю, и по коду.</p>}
                <p className="xs faint">Если письмо не пришло за пару минут, проверьте папку «Спам». Новый код можно запросить через минуту.</p>
              </EmailCodeForm>
            )}
            <p className="xs muted">
              Метрику и Вебмастер подключают через Яндекс ID: если у вас есть Яндекс, удобнее войти через него. Если войдете по почте, Яндекс подключите позже в кабинете.
            </p>
            <p className="xs muted">Уже регистрировались? Входите тем же способом, иначе получится второй аккаунт. Привязать Яндекс ID к аккаунту можно в настройках.</p>
          </>
        )}
        <p className="xs faint">
          Через Яндекс мы просим логин, имя и права на чтение Метрики и Вебмастера.{passwordOn ? " По почте просим адрес и пароль, если вы его задаете." : emailOn ? " По почте просим только адрес." : ""}
        </p>
      </div>
    </main>
  );
}
