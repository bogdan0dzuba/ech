import { useState } from "react";
import { useApi } from "../../api/context";
import { ApiRequestError, type ClientInvite, type ClientLogin as Login } from "../../api/types";
import { Badge, Banner } from "../../ui/kit";
import { cabinetLoginUrl, dayText, ERROR_TEXT, EXPIRED_NO_MAIL, inviteErrorText, mailShort, mailText, resendWait } from "../clientInvitesModel";
import { whenText } from "./view";

type Invited = Extract<Login, { status: "invited" | "expired" }>;

/** Текст, который сотрудник пересылает сам, если письмо не дошло. Ссылка доступа не дает: адрес человек подтверждает кодом. */
export function loginCopyText(site: string, login: Invited, url = cabinetLoginUrl()): string {
  return [
    `Здравствуйте! Для вас открыт кабинет сайта ${site} в Echo AI: там видно результат и статьи на согласование.`,
    `Откройте ${url} и введите адрес ${login.login ?? ""}: на него придет код для входа.`,
    `Приглашение действует до ${dayText(login.expires_at)}.`,
  ].join("\n");
}

/** Карточка на экране устарела: вход уже открыли или пригласили другого, пока вкладка стояла. */
const STALE: Record<string, string> = {
  already_invited: "Этот адрес уже приглашен в этот кабинет. Второе письмо не отправлено.",
  seat_invited: ERROR_TEXT.seat_invited,
  already_joined: "Клиент уже вошел в этот кабинет. Ваше приглашение не создано, письмо не отправлено.",
  client_owns: "Клиент уже сам владеет этим кабинетом. Ваше приглашение не создано, письмо не отправлено.",
};
const CLOSED = "Регистрация закрыта: новый адрес пригласит только суперадмин.";

/** Новое состояние после повторного письма: ответ приходит в виде строки приглашения. */
const resent = (inv: ClientInvite): Login =>
  inv.status === "registered" ? { status: "none", can_invite: false }
    : { status: inv.status, invite_id: inv.id, login: inv.email, expires_at: inv.expires_at, mail_status: inv.mail_status, can_resend: inv.can_resend, resend_after: inv.resend_after };

/**
 * Вход клиента в кабинет, который завел и ведет сотрудник (Issue #1671). Кабинет, адреса и данные прежние: у клиента появляется
 * место в нем. После первого входа статьи согласует и разрешает менять сайт только он. onChanged: вход изменился, а с ним и то, кого ждет
 * сайт, карточку пора перечитать.
 */
export default function ClientLogin({ id, site, first, contact, onChanged }: { id: string; site: string; first: Login; /** контактная почта из карточки: второй раз ее не набирают */ contact?: string | null; onChanged: () => void }) {
  const api = useApi();
  const [login, setLogin] = useState(first);
  // пока поле не трогали, в нем контакт из карточки: исправили контакт, исправился и адрес приглашения
  const [typed, setEmail] = useState<string | null>(null);
  const email = typed ?? contact ?? "";
  const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const [copied, setCopied] = useState(false);

  async function run(call: () => Promise<Login>) {
    if (busy) return;
    setBusy(true); setError(null); setCopied(false);
    try { setLogin(await call()); setEmail(""); setAsk(false); onChanged(); } catch (e) {
      const old = login.status === "none" && e instanceof ApiRequestError ? STALE[e.code] : undefined;
      setStale(!!old);
      setError(old ?? inviteErrorText(e));
    }
    setBusy(false);
  }
  const copy = async (inv: Invited) => {
    try { await navigator.clipboard.writeText(loginCopyText(site, inv)); setCopied(true); } catch { setError("Скопировать не вышло: браузер не дал доступ к буферу."); }
  };

  if (login.status === "own") return null;
  const invited = login.status === "invited" || login.status === "expired" ? login : null;
  const mail = invited && mailShort(invited.mail_status);
  const letter = invited && invited.mail_status !== "accepted" ? mailText(invited.mail_status, invited.status === "expired") : "";
  const wait = invited && resendWait(invited);
  return (
    <div className="stack" data-login={login.status} style={{ minWidth: 0, overflowWrap: "anywhere" }}>
      {login.status === "none" && (login.can_invite ? (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); void run(() => api.openClientLogin(id, email.trim())); }}>
          <p className="small">Клиент войдет в этот же кабинет по коду из письма. После этого статьи согласует и разрешает менять сайт он, а ведет сайт по-прежнему сотрудник.</p>
          {login.signup_closed && <Banner kind="warn">{CLOSED} Человеку, у которого уже есть аккаунт в Echo AI, вход откроется сразу.</Banner>}
          <div className="field">
            <label htmlFor="cl-login-email">Почта клиента</label>
            <input id="cl-login-email" className="input" type="email" autoComplete="off" maxLength={320} value={email} onChange={(e) => setEmail(e.target.value)} />
          </div>
          <div><button type="submit" className="btn primary" disabled={busy || !email.trim()}>{busy ? "Отправляем…" : "Пригласить в кабинет"}</button></div>
        </form>
      ) : <p className="small muted">Пригласить клиента сейчас нельзя: проект удаляется, внутренний или без ведущего.</p>)}

      {invited && mail && <>
        <div className="row-between">
          <span><b>{invited.login ?? "адрес не указан"}</b> <span className="small muted">{invited.status === "expired" ? `приглашение истекло ${dayText(invited.expires_at)}` : `приглашение до ${dayText(invited.expires_at)}`}</span></span>
          <Badge tone={mail.tone} plain={!mail.tone}>{mail.label}</Badge>
        </div>
        <p className="small muted">{letter && `${letter} `}Пока клиент не вошел, статьи согласует сотрудник, который ведет сайт.</p>
        <div className="row">
          <button type="button" className="btn sm" disabled={busy || !invited.can_resend || wait !== null || invited.signup_closed} onClick={() => void run(async () => resent(await api.resendClientInvite(invited.invite_id)))}>{busy ? "Подождите…" : "Отправить заново"}</button>
          {invited.status === "invited" && <button type="button" className="btn ghost sm" disabled={busy} onClick={() => void copy(invited)}>{copied ? "Скопировано" : "Скопировать текст"}</button>}
          <button type="button" className="btn ghost sm" disabled={busy} onClick={() => void run(async () => { await api.cancelClientInvite(invited.invite_id); return { status: "none", can_invite: true }; })}>Отменить приглашение</button>
          {wait && !invited.signup_closed && <span className="xs muted">{wait}</span>}
        </div>
        {invited.signup_closed && <p className="xs muted">Регистрация закрыта: по этому приглашению клиент пока не войдет, письмо не повторить. Отмените его, новое отправит суперадмин.</p>}
        {!invited.can_resend && !letter.includes(EXPIRED_NO_MAIL) && <p className="xs muted">{invited.status === "expired" ? EXPIRED_NO_MAIL : "Писем больше не отправляем: передайте текст сами."}</p>}
      </>}

      {login.status === "joined" && <>
        <div className="row-between">
          <span><b>{login.login ?? "адрес не указан"}</b> <span className="small muted">{login.last_activity_at ? `заходил: ${whenText(login.last_activity_at)?.toLowerCase() ?? "нет данных"}` : "еще не заходил"}</span></span>
          <Badge tone={login.disabled ? "warn" : "ok"}>{login.disabled ? "Аккаунт отключен" : "Доступ открыт"}</Badge>
        </div>
        <p className="small muted">{login.disabled ? "Аккаунт клиента отключен, поэтому статьи согласует сотрудник, который ведет сайт." : "Статьи согласует и разрешает менять сайт клиент."}</p>
        {ask ? (
          <div className="stack" role="group" aria-label="Закрыть вход клиента">
            <p className="small">Клиент перестанет видеть этот кабинет, согласовывать статьи снова будет сотрудник, который ведет сайт. Разрешения менять сайт, которые дал клиент, перестанут действовать.</p>
            <div className="row">
              <button type="button" className="btn danger sm" disabled={busy} onClick={() => void run(() => api.closeClientLogin(id, login.user_id))}>{busy ? "Закрываем…" : "Да, закрыть вход"}</button>
              <button type="button" className="btn ghost sm" disabled={busy} onClick={() => setAsk(false)}>Нет</button>
            </div>
          </div>
        ) : <div><button type="button" className="btn ghost sm" onClick={() => { setAsk(true); setError(null); }}>Закрыть вход</button></div>}
      </>}
      {error && <Banner kind="crit">{error}{stale && <> <button type="button" className="btn sm" onClick={() => { setError(null); onChanged(); }}>Обновить карточку</button></>}</Banner>}
    </div>
  );
}
