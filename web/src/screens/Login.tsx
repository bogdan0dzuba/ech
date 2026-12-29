import { useEffect, useState } from "react";
import { Link, Navigate, useSearchParams } from "react-router-dom";
import { IS_MOCK } from "../api";
import { useApi } from "../api/context";
import { ApiRequestError, type AuthMethods } from "../api/types";
import { EmailCodeForm } from "../auth/EmailCodeForm";
import { PasswordLoginForm } from "../auth/PasswordLoginForm";
import { PasswordOffer } from "../auth/PasswordOffer";
import { SessionError, useSession } from "../auth/session";
import { BRAND, SITE_URL } from "../brand";
import { LEGAL } from "../config";
import { beginLogin } from "../auth/login";
import { leaveAccount, pageNav } from "../auth/accountSwitch";
import type { BrowserAccount } from "../api/types";
import { accountDetail, accountLabel } from "./AccountSwitcher";
import { hasBriefDrafts } from "../briefDrafts";
import { authErrorText, errorText } from "../errors";
import { Banner, DemoTag, LoadingBlock, LogoMark } from "../ui/kit";
import { Segmented } from "../ui/Segmented";
import { withContact } from "../ui/contact";

type Mode = "code" | "password";
const MODE_KEY = "echo.loginMode";
// Способ входа по почте, которым человек входил в этом браузере в прошлый раз (только выбор вкладки, без адреса).
const savedMode = (): Mode => {
  try {
    return localStorage.getItem(MODE_KEY) === "password" ? "password" : "code";
  } catch {
    return "code";
  }
};
const saveMode = (m: Mode) => {
  try {
    localStorage.setItem(MODE_KEY, m);
  } catch {
    // хранилище закрыто: в следующий раз откроется вход по коду
  }
};

export default function Login() {
  const api = useApi();
  const { state, refresh, switchAccount } = useSession();
  const [params] = useSearchParams();
  const [consent, setConsent] = useState(false);
  // Правки анкеты, введенные до истекшего сеанса, помнятся во вкладке (Issue #694): об этом и говорим, а не «пропало».
  const [briefDrafts] = useState(() => hasBriefDrafts());
  // Оферту принимает только новый клиент: кто уже входил, отметку не ставит, сервер ее у него не спросит.
  const [offerTaken, setOfferTaken] = useState(false);
  const [offerMissing, setOfferMissing] = useState(params.get("auth_error") === "offer_required");
  const [touched, setTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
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
  const passwordOn = emailOn && methods?.password === true;
  const [mode, setModeState] = useState<Mode>(savedMode);
  const setMode = (m: Mode) => {
    setModeState(m);
    saveMode(m);
  };
  // «Забыли пароль?»: вход по коду с тем же адресом, затем шаг нового пароля
  const [resetEmail, setResetEmail] = useState<string | null>(null);
  // Шаг пароля после входа по коду (Issue #889): new = аккаунт только что создан, reset = пришли по «Забыли пароль?».
  // Пока шаг открыт, сессию не перечитываем: иначе экран сразу уйдет на главную.
  const [offer, setOffer] = useState<"new" | "reset" | null>(null);
  const shownMode: Mode = passwordOn && resetEmail === null ? mode : "code";
  // «Добавить аккаунт» из меню аккаунта (docs/ACCOUNT-SWITCH.md): экран входа открыт поверх действующего входа, текущий
  // аккаунт остается в браузере. После входа страница загружается заново: ничего из прежнего аккаунта не переносится.
  const adding = params.get("add") === "1" && state.status === "ready";
  // Аккаунты этого браузера с живым сеансом: после «Выйти» и на экране входа в них можно вернуться без кода.
  const [known, setKnown] = useState<BrowserAccount[]>([]);
  const [switching, setSwitching] = useState(false);
  const anon = state.status === "anon";
  useEffect(() => {
    if (!anon) return;
    let alive = true;
    Promise.resolve()
      .then(() => api.browserAccounts()) // сбой и старый сервер без маршрута: просто нет списка
      .then((list) => alive && setKnown(list.filter((a) => !a.current)))
      .catch(() => alive && setKnown([]));
    return () => {
      alive = false;
    };
  }, [api, anon]);
  // Код или пароль принят: форму больше не показываем. Пока ждем /api/me, видно «Проверяем вход…», сбой назван;
  // вернувшаяся без слов форма похожа на неверный пароль, хотя вход уже выполнен.
  const [accepted, setAccepted] = useState<"no" | "checking" | "checked">("no");
  const signedIn = async () => {
    if (adding) {
      leaveAccount();
      pageNav.home();
      return;
    }
    setAccepted("checking");
    await refresh();
    setAccepted("checked");
  };
  const resume = async (a: BrowserAccount) => {
    setSwitching(true);
    setStartError(null);
    try {
      await switchAccount(a.key);
    } catch (e) {
      setStartError(errorText(e));
      setKnown((list) => list.filter((x) => x.key !== a.key));
      setSwitching(false);
    }
  };

  if (state.status === "ready" && offer === null && !adding) return <Navigate to="/" replace />;
  if (accepted === "checked" && state.status === "error") {
    return (
      <main className="login">
        <SessionError state={state} onRetry={() => void signedIn()} />
      </main>
    );
  }
  if (state.status === "loading" || accepted === "checking") {
    return (
      <main className="login">
        <LoadingBlock rows={3} label="Проверяем вход" visible />
      </main>
    );
  }

  const go = async () => {
    if (!needConsent()) return;
    setBusy(true);
    setStartError(null);
    try {
      // Сервер проверяет согласие, ставит cookie состояния и отдает адрес Яндекса. Добавление аккаунта: вкладка
      // заранее забывает прежний аккаунт (возврат с Яндекса и так загружает страницу заново).
      if (adding) leaveAccount();
      await beginLogin(api, offerTaken);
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
    <main className="login-split">
      <section className="login-brand" aria-label={`О кабинете ${BRAND}`}>
        <div className="logo">
          <LogoMark />
          {BRAND}
        </div>
        <div>
          <p className="login-lead">Кабинет вашего сайта: статьи, бриф и подключения в одном месте</p>
        </div>
        <span className="login-foot">{SITE_URL.replace(/^https?:\/\//, "")}</span>
      </section>
      <section className="login-form">
        <div className="login-card">
          {IS_MOCK && (
            <div>
              <DemoTag label="Демо-режим" />
            </div>
          )}
          {offer !== null ? (
            <PasswordOffer
              reason={offer}
              onDone={() => {
                setOffer(null);
                setResetEmail(null);
                void signedIn();
              }}
            />
          ) : (
          <>
          {known.length > 0 && (
            <div className="stack" style={{ gap: 8 }} data-continue-as>
              <h2>Продолжить как</h2>
              {known.map((a) => (
                <button key={a.key} type="button" className="btn lg" disabled={switching} onClick={() => void resume(a)}>
                  <span style={{ display: "grid", textAlign: "left" }}>
                    <span>{accountLabel(a)}</span>
                    {accountDetail(a) && <span className="small muted">{accountDetail(a)}</span>}
                  </span>
                </button>
              ))}
              <p className="xs muted">В эти аккаунты уже входили в этом браузере. Чтобы войти в другой, войдите ниже.</p>
            </div>
          )}
          <div className="stack" style={{ gap: 8 }}>
            <h1>{adding ? "Добавить аккаунт" : "Вход в кабинет"}</h1>
            {adding && (
              <p className="muted">
                Войдите в другой аккаунт. Тот, в котором вы сейчас, останется в меню аккаунта: вернуться в него можно без кода.
                Для другого Яндекс ID выберите его на странице Яндекса. <Link to="/">Отмена</Link>
              </p>
            )}
            {emailOn && !adding && <p className="small muted">Входите впервые? Используйте почту, на которую администратор отправил приглашение после оплаты.</p>}
            {passwordOn ? (
              <p className="muted">Войдите через Яндекс ID или по почте: кодом из письма или паролем, если вы его задали.</p>
            ) : emailOn ? (
              <p className="muted">Войдите через Яндекс ID или по коду из письма. Пароль не нужен.</p>
            ) : (
              <p className="muted">Один вход через Яндекс ID. Пароль не нужен. Тот же вход дает нам доступ к вашим Метрике и Вебмастеру: читаем числа и отправляем в Вебмастер карту сайта.</p>
            )}
          </div>
          {error && <Banner kind="crit">{error}</Banner>}
          {!error && state.status === "anon" && state.reason === "expired" && (
            <Banner kind="warn">
              Сеанс закончился. Войдите снова.{" "}
              {briefDrafts
                ? "Несохраненные правки анкеты остались в этой вкладке и вернутся после входа в тот же аккаунт. Другое несохраненное не сохранилось."
                : "То, что вы не успели сохранить, не сохранилось."}
            </Banner>
          )}
          {startError && <Banner kind="crit">{startError}</Banner>}
          {/* Сервер вход принял, а следующий запрос ушел без него: браузер не сохранил cookie */}
          {accepted === "checked" && state.status === "anon" && state.reason !== "logout" && (
            <Banner kind="crit">Вход принят, но браузер его не сохранил. Разрешите cookie для этого сайта или откройте кабинет в обычном окне, затем войдите снова.</Banner>
          )}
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
              .
            </span>
          </label>
          {touched && !consent && (
            <p id="consent-err" className="error-text" role="alert">
              Без согласия войти нельзя.
            </p>
          )}
          <label className="check-row">
            <input
              type="checkbox"
              checked={offerTaken}
              onChange={(e) => {
                setOfferTaken(e.target.checked);
                setOfferMissing(false);
              }}
              aria-invalid={offerMissing}
            />
            {/* Меняете слова: меняйте и OFFER_CONSENT_VERSION (app/echo_api/config.py) */}
            <span>
              Вхожу впервые, принимаю условия{" "}
              <a href={LEGAL.offerUrl} target="_blank" rel="noopener noreferrer">
                оферты
              </a>{" "}
              и согласен, что статьи и посты выходят автоматически. До выхода их можно посмотреть, изменить и остановить в кабинете. Если вы уже входили, отметка не нужна.
            </span>
          </label>
          <button className="btn yandex lg" onClick={() => void go()} disabled={busy}>
            <span className="ya" aria-hidden="true">Я</span>
            {busy ? "Переходим в Яндекс…" : "Войти через Яндекс ID"}
          </button>
          {emailOn && (
            <>
              <div className="or-line" role="separator" aria-label="или по почте">
                <hr />
                <span className="small muted">или по почте</span>
                <hr />
              </div>
              {passwordOn && resetEmail === null && (
                <Segmented<Mode>
                  label="Как войти по почте"
                  value={shownMode}
                  options={[
                    { id: "code", label: "Код из письма" },
                    { id: "password", label: "Пароль" },
                  ]}
                  onChange={setMode}
                />
              )}
              {resetEmail !== null && (
                <Banner kind="info">
                  Войдите по коду из письма, и сразу зададите новый пароль.{" "}
                  <button className="btn ghost sm" type="button" onClick={() => setResetEmail(null)}>
                    Вернуться к паролю
                  </button>
                </Banner>
              )}
              {shownMode === "password" ? (
                <PasswordLoginForm
                  beforeStart={needConsent}
                  onLogin={async (email, password) => {
                    await api.loginPassword(email, password);
                    await signedIn();
                  }}
                  onForgot={(email) => setResetEmail(email)}
                />
              ) : (
                <EmailCodeForm
                  key={resetEmail ?? "login"}
                  idp="login"
                  startLabel="Получить код"
                  submitLabel="Войти"
                  beforeStart={needConsent}
                  maybeSent
                  initialEmail={resetEmail ?? undefined}
                  onStart={(email) => api.startEmailLogin(email)}
                  onVerify={async (code) => {
                    const r = await api.verifyEmailLogin(code, offerTaken).catch((e: unknown) => {
                      if (e instanceof ApiRequestError && e.code === "offer_required") setOfferMissing(true);
                      throw e;
                    });
                    // Сервер поставил cookie сессии. Новому аккаунту и пришедшему за новым паролем предлагаем пароль,
                    // остальных сразу ведем в кабинет (перечитываем сессию, экран сам уходит на главную).
                    if (resetEmail !== null && passwordOn) setOffer("reset");
                    else if (r?.created && r.password_offer) setOffer("new");
                    else await signedIn();
                  }}
                >
                  <p className="small muted">
                    {withContact("Нет письма за пару минут: проверьте папку «Спам» и адрес. Если вход по этому адресу не открыт, письмо не придет. Раньше входили через Яндекс ID: войдите им. Иначе напишите нам.")}
                  </p>
                </EmailCodeForm>
              )}
              <p className="xs muted">Входите тем же способом, что и в первый раз: иначе получится второй аккаунт.</p>
            </>
          )}
          <p className="xs faint">
            Через Яндекс мы просим логин, имя и доступ к Метрике и Вебмастеру.{emailOn ? " По почте просим только адрес." : ""}
          </p>
          </>
          )}
        </div>
      </section>
    </main>
  );
}
