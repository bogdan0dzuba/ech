import { useState } from "react";
import { Navigate, useSearchParams } from "react-router-dom";
import { IS_MOCK } from "../api";
import { useApi } from "../api/context";
import { useSession } from "../auth/session";
import { BRAND } from "../brand";
import { LEGAL } from "../config";
import { authErrorText } from "../errors";
import { Banner, DemoTag, LoadingBlock, LogoMark } from "../ui/kit";

export default function Login() {
  const api = useApi();
  const { state } = useSession();
  const [params] = useSearchParams();
  const [consent, setConsent] = useState(false);
  const [touched, setTouched] = useState(false);
  const error = authErrorText(params.get("auth_error"));

  if (state.status === "ready") return <Navigate to="/" replace />;
  if (state.status === "loading") {
    return (
      <main className="login">
        <LoadingBlock rows={3} label="Проверяем вход" />
      </main>
    );
  }

  const go = () => {
    if (!consent) {
      setTouched(true);
      return;
    }
    // Сервер сам ставит cookie состояния и ведет на Яндекс. consent=1 обязателен: без него маршрут откажет.
    window.location.assign(api.loginUrl());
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
          <p className="muted">Один вход через Яндекс ID. Пароль не нужен. Тот же вход дает нам доступ на чтение к вашим Метрике и Вебмастеру.</p>
        </div>
        {error && <Banner kind="crit">{error}</Banner>}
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
        <button className="btn yandex lg" onClick={go}>
          Войти через Яндекс ID
        </button>
        <p className="xs faint">Мы просим только логин и имя, права на чтение Метрики и Вебмастера. Почту и телефон не запрашиваем.</p>
      </div>
    </main>
  );
}
