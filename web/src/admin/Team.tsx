import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router-dom";
import { useApi } from "../api/context";
import type { AdminInvite, AdminSection, AdminUser, SignupAllowItem, SignupMode, SignupSettings } from "../api/types";
import { Badge, Banner, ErrorState, LoadingBlock, PageHead, toast } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
import { useHashAnchor } from "../ui/useHashAnchor";
import { hasDraft, registerDraft, takeDraft } from "../auth/returnTo";
import { SuperAdminOnlyNotice } from "./AdminOnly";
import { fmtDateTime, isReauth } from "./aiKeysModel";
import {
  ALL_SECTIONS_TEXT,
  cleanLogin,
  EMPTY_LOGIN_TEXT,
  GRANTED_TEXT,
  GRANT_RESULT_UNKNOWN_TEXT,
  grantResultUnknown,
  INVITED_TEXT,
  INVITE_CABINET_URL,
  inviteMailText,
  isStrictEnable,
  isStrictMode,
  isStrictRights,
  isSuperOnly,
  isStale,
  needsReauth,
  levelOf,
  openedText,
  OWN_LEVEL,
  rightsOnScreen,
  OPEN_WARNING,
  serverAllowlistText,
  SERVER_SOURCE_TEXT,
  SIGNUP_MODES,
  TEAM_OFF_REAUTH,
  TEAM_REAUTH_HINT,
  TEAM_REAUTH_NEAR_TEXT,
  TEAM_REAUTH_TEXT,
  TEAM_STRICT_NEAR_TEXT,
  teamErrorText,
} from "./teamModel";
import TeamRights from "./TeamRights";
import { TotpReauth } from "./Totp";
import { readableSite } from "../domain";

type Load = { status: "loading" } | { status: "error"; error: unknown } | { status: "ready" };
type Notice = { kind: "info" | "warn" | "crit"; text: string };

/** Поле логина с кнопкой. Логин только обрезается по краям: нормализует сервер. */
function LoginForm({ label, button, busyLabel, busy, error, onSubmit, onEdit, hint, draftKey }: { label: string; button: string; busyLabel: string; busy: boolean; error: string | null; onSubmit: (login: string) => Promise<boolean>; onEdit: () => void; hint?: string; draftKey: string }) {
  // Введенное не теряется при повторном входе через Яндекс: поле читают перед уходом, подставляют после возврата (решение 112).
  const [value, setValue] = useState(() => takeDraft(draftKey));
  const valueRef = useRef(value);
  valueRef.current = value;
  useEffect(() => registerDraft(draftKey, () => valueRef.current), [draftKey]);
  const [local, setLocal] = useState<string | null>(null);
  const id = `login-${label.replace(/\s+/g, "-")}`;
  const submit = async (ev: FormEvent) => {
    ev.preventDefault();
    const login = cleanLogin(value);
    if (!login) {
      setLocal(EMPTY_LOGIN_TEXT);
      return;
    }
    setLocal(null);
    if (await onSubmit(login)) setValue("");
  };
  const shown = local ?? error;
  return (
    <form className="stack" onSubmit={(e) => void submit(e)} noValidate aria-label={button}>
      <div className="field">
        <label htmlFor={id}>{label}</label>
        <input
          id={id}
          className={`input ${shown ? "invalid" : ""}`}
          value={value}
          onChange={(e) => {
            setValue(e.target.value);
            setLocal(null);
            onEdit();
          }}
          placeholder="ivan.petrov или ivan.petrov@yandex.ru"
          autoComplete="off"
          spellCheck={false}
          maxLength={320}
          aria-describedby={shown ? `${id}-h ${id}-err` : `${id}-h`}
          aria-invalid={shown ? true : undefined}
        />
        <span id={`${id}-h`} className="hint">
          {hint ?? "Логин Яндекса (с @yandex.ru или без) или любой e-mail."}
        </span>
        {shown && (
          <span id={`${id}-err`} className="error-text" role="alert">
            {shown}
          </span>
        )}
      </div>
      <div className="row">
        <button type="submit" className="btn admin" disabled={busy}>
          {busy ? busyLabel : button}
        </button>
      </div>
    </form>
  );
}

export default function Team() {
  const api = useApi();
  const [load, setLoad] = useState<Load>({ status: "loading" });
  const [admins, setAdmins] = useState<AdminUser[]>([]);
  const [invites, setInvites] = useState<AdminInvite[]>([]);
  const [catalog, setCatalog] = useState<AdminSection[]>([]);
  const [busySections, setBusySections] = useState<string | null>(null);
  const [sectionError, setSectionError] = useState<{ id: string; text: string } | null>(null);
  const [signup, setSignup] = useState<SignupSettings | null>(null);
  const [reauth, setReauth] = useState(false);
  const [adminNotice, setAdminNotice] = useState<Notice | null>(null);
  const [signupNotice, setSignupNotice] = useState<Notice | null>(null);
  const [grantError, setGrantError] = useState<string | null>(null);
  const [allowError, setAllowError] = useState<string | null>(null);
  const [granting, setGranting] = useState(false);
  const [allowing, setAllowing] = useState(false);
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [disablingId, setDisablingId] = useState<string | null>(null);
  const [resetAsk, setResetAsk] = useState<string | null>(null);
  const [revoking, setRevoking] = useState(false);
  const [busyInvite, setBusyInvite] = useState<string | null>(null);
  const [busyAllow, setBusyAllow] = useState<string | null>(null);
  const [savingMode, setSavingMode] = useState(false);
  const alive = useAlive();
  // Раскрытое под строками: «Права» и «Еще» каждого человека, «rights:<id>» и «more:<id>»
  const [opened, setOpened] = useState<string[]>([]);
  const toggle = (key: string) => setOpened((xs) => (xs.includes(key) ? xs.filter((x) => x !== key) : [...xs, key]));
  const list = useRef<HTMLUListElement>(null);
  // Форма закрылась вместе с фокусом: он переходит на кнопку «Права» этого человека, когда она снова доступна
  const [focusRights, setFocusRights] = useState<string | null>(null);
  useEffect(() => {
    if (!focusRights || busySections !== null) return;
    list.current?.querySelector<HTMLElement>(`[data-rights="${focusRights}"]`)?.focus();
    setFocusRights(null);
  }, [focusRights, busySections]);
  /** Закрыть «Права» и вернуть клавиатуру на кнопку, которой их открыли. */
  const closeRights = (id: string) => {
    setSectionError(null);
    setOpened((xs) => xs.filter((x) => x !== `rights:${id}`));
    setFocusRights(id);
  };
  // Введенный до повторного входа логин ждет в своем поле, поэтому поле сразу открыто
  const [adding, setAdding] = useState(() => hasDraft("team-admin-login"));
  const { hash } = useLocation();
  const [tuning, setTuning] = useState(() => hash === "#registration" || hasDraft("team-allow-login"));
  const reauthRef = useRef<HTMLDivElement>(null);
  const signupRef = useRef<HTMLElement>(null);
  useHashAnchor("#registration", signupRef, signup !== null);
  // Плашка повторного входа стоит вверху страницы. Каждый отказ reauth_required (в том числе когда плашка уже стоит
  // с загрузки страницы) прокручивает к ней, а не оставляет без отклика (приемка PR 482).
  const [reauthTick, setReauthTick] = useState(0);
  useEffect(() => {
    if (reauthTick > 0) reauthRef.current?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
  }, [reauthTick]);

  const fetchAll = useCallback(async () => {
    const [team, s] = await Promise.all([api.listAdmins(), api.getSignup()]);
    if (!alive.current) return;
    setAdmins(team.items);
    setInvites(team.invites);
    setCatalog(team.catalog);
    setSignup(s);
    // fresh_until пуст или уже прошел: изменения потребуют повторного входа.
    setReauth(needsReauth(team.fresh_until));
  }, [api]);

  const reload = useCallback(() => {
    setLoad({ status: "loading" });
    fetchAll().then(
      () => alive.current && setLoad({ status: "ready" }),
      (error) => alive.current && setLoad({ status: "error", error }),
    );
  }, [fetchAll]);
  useEffect(reload, [reload]);

  /** Ошибка действия: нужен повторный вход покажет плашку с кнопкой, остальное текстом. Устаревший список перечитываем. */
  const failure = (e: unknown, strict = false): string | null => {
    if (isReauth(e)) {
      setReauth(true);
      setReauthTick((n) => n + 1);
      // одно сообщение у действия: прежние отказы других форм снимаем
      setGrantError(null);
      setAllowError(null);
      setSectionError(null);
      return strict ? TEAM_STRICT_NEAR_TEXT : TEAM_REAUTH_NEAR_TEXT;
    }
    if (isStale(e)) void fetchAll().catch(() => {});
    return teamErrorText(e);
  };

  async function grant(login: string): Promise<boolean> {
    setGranting(true);
    setGrantError(null);
    setAdminNotice(null);
    try {
      const r = await api.grantAdmin(login);
      if (!alive.current) return false;
      setReauth(false);
      setAdding(false);
      if (r.result === "granted") {
        setOpened((xs) => [...xs.filter((x) => x !== `rights:${r.item.id}`), `rights:${r.item.id}`]);
        setAdmins((xs) => [...xs.filter((x) => x.id !== r.item.id), r.item]);
        setFocusRights(r.item.id);
        setAdminNotice({ kind: "info", text: GRANTED_TEXT });
      } else {
        if (r.invite.mail_status === "inactive") {
          setAdminNotice({ kind: "warn", text: inviteMailText("inactive") });
          void fetchAll().catch(() => {});
        } else {
          setInvites((xs) => [...xs.filter((x) => x.id !== r.invite.id), r.invite]);
          setAdminNotice({
            kind: r.invite.mail_status === "accepted" ? "info" : "warn",
            text: `${INVITED_TEXT} ${inviteMailText(r.invite.mail_status)}`,
          });
        }
      }
      return true;
    } catch (e) {
      if (alive.current) {
        if (grantResultUnknown(e)) {
          setGrantError(GRANT_RESULT_UNKNOWN_TEXT);
          void fetchAll().catch(() => {});
        } else {
          setGrantError(failure(e));
        }
      }
      return false;
    } finally {
      if (alive.current) setGranting(false);
    }
  }

  async function toggleDisabled(u: AdminUser) {
    setDisablingId(u.id);
    setAdminNotice(null);
    try {
      const next = await api.setAdminDisabled(u.id, !u.disabled);
      if (!alive.current) return;
      setReauth(false);
      setAdmins((xs) => xs.map((x) => (x.id === u.id ? { ...x, disabled: next.disabled } : x)));
      toast(next.disabled ? "Вход отключен, сессии закрыты" : "Вход включен");
    } catch (e) {
      if (!alive.current) return;
      const text = failure(e, isStrictEnable(catalog, u.sections, u.disabled));
      if (text) setAdminNotice({ kind: "crit", text });
    } finally {
      if (alive.current) setDisablingId(null);
    }
  }

  /** Сброс приложения TOTP админа (потерял телефон и коды, Issue #64): его сессии закрываются на сервере. */
  async function resetTotp(u: AdminUser) {
    setResetAsk(null);
    setDisablingId(u.id);
    setAdminNotice(null);
    try {
      const next = await api.resetAdminTotp(u.id);
      if (!alive.current) return;
      setReauth(false);
      setAdmins((xs) => xs.map((x) => (x.id === u.id ? { ...x, totp: next.totp } : x)));
      toast("Приложение сброшено: админ войдет заново и подключит новое");
    } catch (e) {
      if (!alive.current) return;
      const text = failure(e, true);
      if (text) setAdminNotice({ kind: "crit", text });
    } finally {
      if (alive.current) setDisablingId(null);
    }
  }

  async function revoke(u: AdminUser) {
    setRevoking(true);
    setAdminNotice(null);
    try {
      await api.revokeAdmin(u.id, u.projects.map((p) => p.id));
      if (!alive.current) return;
      setReauth(false);
      setAdmins((xs) => xs.filter((x) => x.id !== u.id));
      setConfirmId(null);
      toast("Права сняты");
    } catch (e) {
      if (!alive.current) return;
      const text = failure(e);
      setConfirmId(null);
      if (text) setAdminNotice({ kind: "crit", text });
    } finally {
      if (alive.current) setRevoking(false);
    }
  }

  /** Весь набор уходит разом. Пока идет запрос, права всех заблокированы; при ошибке отмеченное остается в форме. */
  async function saveRights(u: AdminUser, sections: string[]) {
    // Один запрос за раз на весь экран: набор уходит целиком, и параллельный запрос мог бы затереть соседнее изменение.
    if (busySections !== null) return;
    setBusySections(u.id);
    setSectionError(null);
    setAdminNotice(null);
    try {
      const saved = await api.setAdminSections(u.id, sections);
      if (!alive.current) return;
      setReauth(false);
      setAdmins((xs) => xs.map((x) => (x.id === saved.id ? { ...x, sections: saved.sections } : x)));
      closeRights(u.id);
      toast("Права сохранены");
    } catch (e) {
      if (!alive.current) return;
      const text = failure(e, isStrictRights(catalog, u.sections, sections));
      if (text) setSectionError({ id: u.id, text });
    } finally {
      if (alive.current) setBusySections(null);
    }
  }

  async function cancelInvite(inv: AdminInvite) {
    setBusyInvite(inv.id);
    setAdminNotice(null);
    try {
      await api.cancelAdminInvite(inv.id);
      if (!alive.current) return;
      setReauth(false);
      setInvites((xs) => xs.filter((x) => x.id !== inv.id));
      toast("Приглашение отменено");
    } catch (e) {
      if (!alive.current) return;
      const text = failure(e);
      if (text) setAdminNotice({ kind: "crit", text });
    } finally {
      if (alive.current) setBusyInvite(null);
    }
  }

  async function changeMode(mode: SignupMode) {
    if (!signup || signup.mode === mode) return;
    setSavingMode(true);
    setSignupNotice(null);
    try {
      const s = await api.setSignupMode(mode);
      if (!alive.current) return;
      setReauth(false);
      setSignup(s);
    } catch (e) {
      if (!alive.current) return;
      const text = failure(e, isStrictMode(mode));
      if (text) setSignupNotice({ kind: "crit", text });
    } finally {
      if (alive.current) setSavingMode(false);
    }
  }

  async function addAllowed(login: string): Promise<boolean> {
    setAllowing(true);
    setAllowError(null);
    setSignupNotice(null);
    try {
      const item = await api.addSignupLogin(login);
      if (!alive.current) return false;
      setReauth(false);
      setSignup((s) => (s ? { ...s, allowlist: [...s.allowlist.filter((x) => x.id !== item.id), item] } : s));
      return true;
    } catch (e) {
      if (alive.current) setAllowError(failure(e));
      return false;
    } finally {
      if (alive.current) setAllowing(false);
    }
  }

  async function removeAllowed(item: SignupAllowItem) {
    setBusyAllow(item.id);
    setSignupNotice(null);
    try {
      await api.removeSignupLogin(item.id);
      if (!alive.current) return;
      setReauth(false);
      setSignup((s) => (s ? { ...s, allowlist: s.allowlist.filter((x) => x.id !== item.id) } : s));
    } catch (e) {
      if (!alive.current) return;
      const text = failure(e);
      if (text) setSignupNotice({ kind: "crit", text });
    } finally {
      if (alive.current) setBusyAllow(null);
    }
  }

  const head = <PageHead title="Команда" />;

  if (load.status === "loading") {
    return (
      <div className="stack-lg">
        {head}
        <LoadingBlock rows={4} label="Загружаем админов и регистрацию" />
      </div>
    );
  }
  if (load.status === "error") {
    if (isSuperOnly(load.error)) return <SuperAdminOnlyNotice />;
    return (
      <div className="stack-lg">
        {head}
        <ErrorState title="Не удалось загрузить раздел" hint={teamErrorText(load.error)} onRetry={reload} />
      </div>
    );
  }

  const serverNote = signup ? serverAllowlistText(signup.server_allowlist_count) : null;
  return (
    <div className="stack-lg">
      <PageHead title="Команда">
        <button type="button" className="btn admin" aria-expanded={adding} onClick={() => { setAdding(!adding); setGrantError(null); }}>＋ Добавить администратора</button>
      </PageHead>
      {reauth && (
        <div ref={reauthRef}>
          <TotpReauth text={TEAM_REAUTH_TEXT} hint={TEAM_REAUTH_HINT} offText={TEAM_OFF_REAUTH} onDone={() => setReauth(false)} />
        </div>
      )}

      {adding && (
        <section className="card stack" aria-labelledby="t-add-h">
          <h2 id="t-add-h">Новый администратор</h2>
          <LoginForm label="Логин Яндекса или e-mail" button="Добавить админа" busyLabel="Добавляем…" busy={granting} error={grantError} onSubmit={grant} onEdit={() => setGrantError(null)} draftKey="team-admin-login" hint="Если указан e-mail и пользователя еще нет, при добавлении будет отправлено одно письмо. По логину без адреса создается только приглашение. Права назначают после добавления." />
        </section>
      )}

      <section className="card stack" aria-labelledby="t-admins-h">
        <div className="panel-title" style={{ marginBottom: 0 }}>
          <h2 id="t-admins-h">Сотрудники</h2>
        </div>
        {adminNotice && <div role="status"><Banner kind={adminNotice.kind}>{adminNotice.text}</Banner></div>}
        <ul ref={list} className="team-list" aria-label="Сотрудники">
          {admins.map((u) => {
            const superAdmin = u.platform_role === "super_admin";
            const canRevoke = u.platform_role === "admin" && !u.is_me;
            const rights = `rights:${u.id}`;
            const more = `more:${u.id}`;
            const grantable = rightsOnScreen(catalog, u.sections);
            return (
              <li key={u.id}>
                <div className="team-row">
                  <span className="team-who">
                    {u.display_name && <b>{u.display_name}</b>}
                    <span className={u.display_name ? "small muted" : undefined}><span>{superAdmin ? "Суперадмин" : levelOf(u.sections)?.label ?? OWN_LEVEL}</span> · <span className="mono">{u.login}</span></span>
                  </span>
                  <span className="team-access">
                    <span>{superAdmin ? ALL_SECTIONS_TEXT : grantable.length > 0 ? openedText(grantable, u.sections) : ""}</span>
                    <span className="team-tags">
                      {u.disabled ? <Badge tone="warn">Вход отключен</Badge> : <span className="small muted">Вход открыт</span>}
                      {!u.totp && <Badge tone="warn">Приложение для кодов не подключено</Badge>}
                    </span>
                  </span>
                  <span className="team-acts">
                    {u.is_me && <Badge plain>это вы</Badge>}
                    {!superAdmin && grantable.length > 0 && <button type="button" className="btn sm" data-rights={u.id} aria-label={`Права: ${u.login}`} aria-expanded={opened.includes(rights)} disabled={busySections !== null} onClick={() => (opened.includes(rights) ? closeRights(u.id) : toggle(rights))}>Права</button>}
                    {canRevoke && <button type="button" className="btn sm ghost" aria-label={`Еще: ${u.login}`} aria-expanded={opened.includes(more)} onClick={() => toggle(more)}>Еще</button>}
                  </span>
                </div>
                {opened.includes(rights) && !superAdmin && grantable.length > 0 && (
                  <TeamRights u={u} catalog={catalog} busy={busySections === u.id} locked={busySections !== null} error={sectionError?.id === u.id ? sectionError.text : null} onSave={(next) => void saveRights(u, next)} onClose={() => closeRights(u.id)} />
                )}
                {opened.includes(more) && canRevoke && (
                  <div className="stack team-more">
                    <span className="small muted">Последний вход: {u.last_login_at ? fmtDateTime(u.last_login_at) : "не входил"}</span>
                    <div className="row" style={{ gap: 8 }}>
                      <button className="btn sm" disabled={disablingId !== null} onClick={() => void toggleDisabled(u)} aria-label={`${u.disabled ? "Включить" : "Отключить"} вход у «${u.login}»`}>
                        {disablingId === u.id ? "Сохраняем…" : u.disabled ? "Включить вход" : "Отключить вход"}
                      </button>
                      {u.totp && resetAsk !== u.id && (
                        <button className="btn sm" disabled={disablingId !== null} onClick={() => setResetAsk(u.id)} aria-label={`Сбросить приложение для кодов у «${u.login}»`}>
                          Сбросить приложение
                        </button>
                      )}
                      {resetAsk === u.id && (
                        <span className="row" style={{ gap: 6 }} role="group" aria-label={`Подтверждение сброса у «${u.login}»`}>
                          <span className="small">Админ выйдет везде и подключит новое приложение после входа.</span>
                          <button className="btn sm danger" disabled={disablingId !== null} onClick={() => void resetTotp(u)}>
                            Да, сбросить
                          </button>
                          <button className="btn sm ghost" disabled={disablingId !== null} onClick={() => setResetAsk(null)}>
                            Отмена
                          </button>
                        </span>
                      )}
                      {confirmId !== u.id && (
                        <button className="btn sm danger" onClick={() => setConfirmId(u.id)} aria-label={`Снять права у «${u.login}»`}>
                          Снять права
                        </button>
                      )}
                    </div>
                    {confirmId === u.id && (
                      <Banner kind="warn">
                        <b>Снять права админа у «{u.login}»?</b> Доступ к админке пропадет сразу. Вернуть права можно, выдав их заново.
                        {u.projects.length > 0 && (
                          <>
                            <p>За этим человеком сайты клиентов. Без прав админа он останется их владельцем: сможет войти и видеть их данные. Если человек уходит, отключите ему вход и передайте каждый сайт: откройте его и нажмите «Передать другому сотруднику». Передать нельзя: оставьте вход отключенным, а права не снимайте.</p>
                            <ul aria-label="Сайты этого человека">
                              {u.projects.map((p) => (
                                <li key={p.id}>
                                  <Link to={`/admin/clients/${encodeURIComponent(p.id)}`}>{readableSite(p.url) ?? `${p.name} (адреса сайта нет)`}</Link>
                                </li>
                              ))}
                            </ul>
                          </>
                        )}
                        <span className="row" style={{ marginTop: 10 }}>
                          <button className="btn danger sm" onClick={() => void revoke(u)} disabled={revoking}>
                            {revoking ? "Снимаем…" : u.projects.length > 0 ? "Снять права, сайты оставить ему" : "Да, снять права"}
                          </button>
                          <button className="btn ghost sm" onClick={() => setConfirmId(null)} disabled={revoking}>
                            Не снимать
                          </button>
                        </span>
                      </Banner>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </section>

      {invites.length > 0 && <section className="card stack" aria-labelledby="t-invites-h">
        <div className="panel-title" style={{ marginBottom: 0 }}>
          <h2 id="t-invites-h">Приглашения админов</h2>
        </div>
        <p className="small muted">Адрес кабинета для ручной передачи: <a href={INVITE_CABINET_URL}>{INVITE_CABINET_URL}</a></p>
          <ul className="stack" style={{ listStyle: "none", margin: 0, padding: 0 }} aria-label="Приглашения админов">
            {invites.map((inv) => (
              <li key={inv.id} className="row-between">
                <div className="stack" style={{ gap: 2 }}>
                  <b className="mono">{inv.login}</b>
                  <span className="small muted">
                    Создано {fmtDateTime(inv.created_at)}, действует до {fmtDateTime(inv.expires_at)}
                  </span>
                  <span className="small muted">{inviteMailText(inv.mail_status)}</span>
                </div>
                <button className="btn sm" onClick={() => void cancelInvite(inv)} disabled={busyInvite === inv.id} aria-label={`Отменить приглашение «${inv.login}»`}>
                  {busyInvite === inv.id ? "Отменяем…" : "Отменить"}
                </button>
              </li>
            ))}
          </ul>
      </section>}

      {signup && (
        <section ref={signupRef} className="card stack page-anchor" aria-labelledby="t-signup-h">
          <div className="panel-title" style={{ marginBottom: 0 }}>
            <h2 id="t-signup-h">Регистрация</h2>
            <button type="button" className="btn sm" aria-label="Настроить регистрацию" aria-expanded={tuning} onClick={() => setTuning(!tuning)}>{tuning ? "Свернуть" : "Настроить"}</button>
          </div>
          {!tuning && <p className="muted">{signup.paid_only ? "Клиенты приходят по приглашению после оплаты" : `${SIGNUP_MODES.find((m) => m.mode === signup.mode)?.label ?? "Режим неизвестен"}. Разрешенных логинов: ${signup.allowlist.length + (signup.mode === "allowlist" ? signup.server_allowlist_count : 0)}`}</p>}
          {tuning && <>
          {signupNotice && <Banner kind={signupNotice.kind}>{signupNotice.text}</Banner>}
          {signup.paid_only && <Banner kind="info">Самостоятельная регистрация отключена. Клиенту нужны оплаченный тариф и приглашение из раздела «Клиенты». Приглашения сотрудников действуют отдельно.</Banner>}
          {signup.mode_source === "server" && <Banner kind="info">{SERVER_SOURCE_TEXT}</Banner>}
          <fieldset className="stack" style={{ border: 0, margin: 0, padding: 0 }} disabled={savingMode}>
            <legend className="small muted" style={{ padding: 0, marginBottom: 6 }}>
              {signup.paid_only ? "Кто приглашает клиентов" : "Режим регистрации"}
            </legend>
            {(signup.paid_only
            ? [
                { mode: "closed" as const, label: "Только суперадмин", hint: "Приглашения других администраторов временно не действуют." },
                { mode: "allowlist" as const, label: "Администраторы, которые назначают тарифы", hint: "Приглашение можно выдать в разделе «Клиенты» после оплаты." },
              ]
            : SIGNUP_MODES).map((m) => (
              <label key={m.mode} className="check-row">
                <input
                  type="radio"
                  name="signup-mode"
                  value={m.mode}
                  checked={(signup.paid_only && signup.mode === "open" ? "allowlist" : signup.mode) === m.mode}
                  onChange={() => void changeMode(m.mode)}
                  aria-labelledby={`mode-${m.mode}-l`}
                  aria-describedby={`mode-${m.mode}-h`}
                />
                <span>
                  <b id={`mode-${m.mode}-l`}>{m.label}</b>
                  <br />
                  <span id={`mode-${m.mode}-h`} className="small">
                    {m.hint}
                    {m.mode === "open" && ` ${OPEN_WARNING}`}
                  </span>
                </span>
              </label>
            ))}
          </fieldset>
          {!signup.paid_only && <>
          {serverNote && signup?.mode === "allowlist" && <p className="small muted">{serverNote}</p>}

          <h3 style={{ margin: "8px 0 0" }}>Разрешенные логины</h3>
          {signup.allowlist.length === 0 ? (
            <p className="muted small">Список пуст.</p>
          ) : (
            <ul className="stack" style={{ listStyle: "none", margin: 0, padding: 0 }} aria-label="Разрешенные логины">
              {signup.allowlist.map((it) => (
                <li key={it.id} className="row-between">
                  <div className="stack" style={{ gap: 2 }}>
                    <b className="mono">{it.login}</b>
                    <span className="small muted">Добавлен {fmtDateTime(it.created_at)}</span>
                  </div>
                  <span className="row" style={{ gap: 8 }}>
                    {it.used_at && <Badge tone="ok">зарегистрировался</Badge>}
                    <button className="btn sm danger" onClick={() => void removeAllowed(it)} disabled={busyAllow === it.id} aria-label={`Удалить «${it.login}» из списка`}>
                      {busyAllow === it.id ? "Удаляем…" : "Удалить"}
                    </button>
                  </span>
                </li>
              ))}
            </ul>
          )}
          <LoginForm label="Логин Яндекса или e-mail для списка" button="Добавить в список" busyLabel="Добавляем…" busy={allowing} error={allowError} onSubmit={addAllowed} onEdit={() => setAllowError(null)} draftKey="team-allow-login" />
          </>}
          </>}
        </section>
      )}
    </div>
  );
}
