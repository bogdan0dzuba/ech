import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import type { LoginMethods } from "../api/types";
import { EmailCodeForm } from "../auth/EmailCodeForm";
import { beginLink } from "../auth/login";
import { PASSWORD_HINT, PASSWORD_MIN, PasswordInput } from "../auth/PasswordInput";
import { useMe, useSession } from "../auth/session";
import { emailErrorText, passwordErrorText } from "../errors";
import { googleVisible } from "../google";
import { Banner, fmtDate, toast } from "../ui/kit";
import "../styles/password.css";

type Open = null | "email" | "password" | "remove-password" | "unlink-yandex" | "unlink-email";

const ended = (n: number) => (n > 0 ? ` Другие сеансы закрыты: ${n}.` : "");

/**
 * «Способы входа» в настройках (Issue #889): Яндекс ID, почта и пароль; привязать, сменить, отвязать. Отвязать можно, только
 * если остается другой способ; пароль работает вместе с почтой. Способы входа сервер отдает отдельным запросом: если он не
 * ответил, карточка показывает то, что есть в сессии, без строки пароля и без отвязки.
 */
export function LoginMethodsCard() {
  const me = useMe();
  const api = useApi();
  const { refresh } = useSession();
  const googleHint = googleVisible(me);
  const [methods, setMethods] = useState<LoginMethods | null>(null);
  // Почту можно привязать, только если вход по почте включен на сервере (иначе код не придет).
  const [emailOn, setEmailOn] = useState(false);
  const [open, setOpen] = useState<Open>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [linkBusy, setLinkBusy] = useState(false);
  const [password, setPassword] = useState("");
  const [current, setCurrent] = useState("");

  const load = useCallback(async () => {
    try {
      setMethods(await api.loginMethods());
    } catch {
      setMethods(null);
    }
  }, [api]);
  useEffect(() => {
    let alive = true;
    void api.authMethods().then((m) => alive && setEmailOn(m.email));
    return () => {
      alive = false;
    };
  }, [api]);
  useEffect(() => {
    void load();
  }, [load, me.user.email, me.user.yandex_linked]);

  const fresh = methods?.fresh_until ? new Date(methods.fresh_until).getTime() > Date.now() : false;
  const pwSet = methods?.password.set === true;
  const pwAvailable = methods?.available.password === true;
  const needCurrent = pwSet && !fresh;

  function show(next: Open) {
    setOpen(next);
    setError(null);
    setDone(null);
    setPassword("");
    setCurrent("");
  }

  async function run(action: () => Promise<string>) {
    setBusy(true);
    setError(null);
    try {
      const text = await action();
      setOpen(null);
      setDone(text);
      setPassword("");
      setCurrent("");
      await refresh();
      await load();
    } catch (e) {
      setError(passwordErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function linkYandex() {
    setLinkBusy(true);
    setError(null);
    try {
      await beginLink(api);
    } catch (e) {
      setError(emailErrorText(e));
      setLinkBusy(false);
    }
  }

  function savePassword(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    if (password.length < PASSWORD_MIN) {
      setError(`Нужно не меньше ${PASSWORD_MIN} знаков.`);
      return;
    }
    if (needCurrent && !current) {
      setError("Введите текущий пароль.");
      return;
    }
    void run(async () => {
      const r = await api.setPassword(password, current || undefined);
      toast(pwSet ? "Пароль изменен" : "Пароль задан");
      return (pwSet ? "Пароль изменен." : "Пароль задан: теперь можно входить по почте и паролю.") + ended(r.sessions_ended);
    });
  }

  const yandexLinked = methods?.yandex.linked ?? me.user.yandex_linked;
  const email = methods ? methods.email.address : me.user.email;

  return (
    <section className="card stack login-methods" id="login-methods" aria-labelledby="login-h">
      <div className="panel-title">
        <h2 id="login-h">Способы входа</h2>
      </div>
      <p className="small muted">Входите тем способом, которым регистрировались: иначе получится второй аккаунт. Привяжите второй способ, и войти можно будет любым.</p>
      {done && <Banner kind="info">{done}</Banner>}
      {error && <Banner kind="crit">{error}</Banner>}

      <div className="lm-row">
        <div>
          <b>Яндекс ID</b>
          <p className="small muted">{yandexLinked ? `Привязан${me.user.yandex_login ? `: ${me.user.yandex_login}` : ""}` : "Не привязан"}</p>
        </div>
        <div className="lm-actions">
          {!yandexLinked && (
            <button className="btn" onClick={() => void linkYandex()} disabled={linkBusy}>
              {linkBusy ? "Переходим в Яндекс…" : "Привязать Яндекс ID"}
            </button>
          )}
          {methods?.can_unlink.yandex && open !== "unlink-yandex" && (
            <button className="btn ghost" onClick={() => show("unlink-yandex")}>
              Отвязать
            </button>
          )}
        </div>
      </div>
      {open === "unlink-yandex" && (
        <Banner kind="warn">
          <b>Отвязать Яндекс ID?</b> Войти можно будет по почте {email}. Другие устройства выйдут из кабинета. Метрика и Вебмастер остаются подключенными.
          <span className="row" style={{ marginTop: 10 }}>
            <button className="btn danger sm" disabled={busy} onClick={() => void run(async () => "Яндекс ID отвязан." + ended((await api.unlinkYandex()).sessions_ended))}>
              {busy ? "Отвязываем…" : "Да, отвязать"}
            </button>
            <button className="btn ghost sm" onClick={() => show(null)} disabled={busy}>
              Отмена
            </button>
          </span>
        </Banner>
      )}

      <div className="lm-row">
        <div>
          <b>Почта</b>
          <p className="small muted">{email ? `Привязана: ${email}` : "Не привязана"}</p>
          {/* решение 949: адрес из Яндекс ID только пример, привязывается любая почта и только кодом из письма */}
          {!email && emailOn && me.user.yandex_email && <p className="small muted">Например, адрес из Яндекс ID: {me.user.yandex_email}</p>}
        </div>
        <div className="lm-actions">
          {open !== "email" && emailOn && (
            <button className="btn" onClick={() => show("email")}>
              {email ? "Сменить почту" : "Привязать почту"}
            </button>
          )}
          {methods?.can_unlink.email && open !== "unlink-email" && (
            <button className="btn ghost" onClick={() => show("unlink-email")}>
              Отвязать
            </button>
          )}
        </div>
      </div>
      {open === "email" && emailOn && (
        <EmailCodeForm
          idp="acc"
          googleHint={googleHint}
          startLabel="Получить код"
          submitLabel="Подтвердить почту"
          onCancel={() => show(null)}
          onStart={(addr) => api.startAccountEmail(addr)}
          onVerify={async (code) => {
            const r = await api.verifyAccountEmail(code);
            setOpen(null);
            setDone(
              r.merged
                ? "Эта почта была в другом вашем аккаунте, и мы объединили их: вы работаете в аккаунте с данными, пустой удален. Если входили через Яндекс, привяжите его здесь заново."
                : "Почта привязана.",
            );
            await refresh();
          }}
        >
          <p className="xs faint">Если письмо не пришло за пару минут, проверьте папку «Спам». Новый код можно запросить через минуту.</p>
        </EmailCodeForm>
      )}
      {open === "unlink-email" && (
        <Banner kind="warn">
          <b>Отвязать почту?</b> Входить можно будет только через Яндекс ID.{pwSet ? " Пароль тоже удалится: без почты им не войти." : ""} Другие устройства выйдут из кабинета.
          <span className="row" style={{ marginTop: 10 }}>
            <button className="btn danger sm" disabled={busy} onClick={() => void run(async () => "Почта отвязана." + ended((await api.unlinkEmail()).sessions_ended))}>
              {busy ? "Отвязываем…" : "Да, отвязать"}
            </button>
            <button className="btn ghost sm" onClick={() => show(null)} disabled={busy}>
              Отмена
            </button>
          </span>
        </Banner>
      )}

      {methods && (pwAvailable || pwSet) && (
        <div className="lm-row">
          <div>
            <b>Пароль</b>
            <p className="small muted">
              {methods.password_needs_totp
                ? "Администратору пароль доступен только вместе с приложением для кодов входа. Подключите его в разделе «Безопасность» админки."
                : pwSet
                  ? `Задан ${fmtDate(methods.password.set_at)}. Вход: почта и пароль, без письма.`
                  : email
                    ? "Не задан. По желанию: чтобы входить без письма."
                    : "Сначала привяжите почту: пароль работает вместе с ней."}
            </p>
          </div>
          <div className="lm-actions">
            {email && !methods.password_needs_totp && open !== "password" && (
              <button className="btn" onClick={() => show("password")}>
                {pwSet ? "Сменить пароль" : "Задать пароль"}
              </button>
            )}
            {pwSet && open !== "remove-password" && (
              <button className="btn ghost" onClick={() => show("remove-password")}>
                Удалить пароль
              </button>
            )}
          </div>
        </div>
      )}
      {open === "password" && (
        <form className="stack" onSubmit={savePassword} noValidate>
          {needCurrent && (
            <>
              <PasswordInput id="acc-current" label="Текущий пароль" value={current} onChange={setCurrent} autoComplete="current-password" autoFocus />
              <p className="xs faint">Не помните текущий? Выйдите и войдите по коду из письма: первые 10 минут после входа он не нужен.</p>
            </>
          )}
          <PasswordInput id="acc-new" label="Новый пароль" value={password} onChange={setPassword} autoComplete="new-password" describedBy="acc-pw-hint" autoFocus={!needCurrent} />
          <p id="acc-pw-hint" className="xs faint">
            {PASSWORD_HINT} После сохранения другие устройства выйдут из кабинета.
          </p>
          <div className="row">
            <button className="btn primary" type="submit" disabled={busy}>
              {busy ? "Сохраняем…" : "Сохранить пароль"}
            </button>
            <button className="btn ghost" type="button" onClick={() => show(null)} disabled={busy}>
              Отмена
            </button>
          </div>
        </form>
      )}
      {open === "remove-password" && (
        <Banner kind="warn">
          <b>Удалить пароль?</b> Входить можно будет по коду из письма{yandexLinked ? " или через Яндекс ID" : ""}. Другие устройства выйдут из кабинета.
          {needCurrent && (
            <span className="stack" style={{ marginTop: 10 }}>
              <PasswordInput id="acc-remove-current" label="Текущий пароль" value={current} onChange={setCurrent} autoComplete="current-password" />
            </span>
          )}
          <span className="row" style={{ marginTop: 10 }}>
            <button
              className="btn danger sm"
              disabled={busy || (needCurrent && !current)}
              onClick={() => void run(async () => "Пароль удален." + ended((await api.removePassword(current || undefined)).sessions_ended))}
            >
              {busy ? "Удаляем…" : "Да, удалить"}
            </button>
            <button className="btn ghost sm" onClick={() => show(null)} disabled={busy}>
              Отмена
            </button>
          </span>
        </Banner>
      )}
      {methods && !fresh && (
        <p className="xs faint">Привязать новый способ, отвязать или задать первый пароль можно в первые 10 минут после входа: так украденный старый сеанс не сменит вам вход.</p>
      )}
    </section>
  );
}
