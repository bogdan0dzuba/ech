// Сбор контактов и отзыв согласия: общая часть «Продаж» и прежнего списка заявок.
import { useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type AuditConsent, type LeadContactKind, type LeadErase, type LeadMailStop } from "../api/types";
import { Badge, Banner } from "../ui/kit";
import { fmtDateTime, isReauth } from "./aiKeysModel";
import { CONSENT_VERSION_RE, leadErrorText, todayIso } from "./leadsModel";
import { needsReauth, TEAM_REAUTH_TEXT } from "./teamModel";
import { TotpReauth } from "./Totp";
import "../screens/Settings.css";

export function eraseText(r: LeadErase, limit: number): string {
  const parts = [r.erased === 0 ? "Подходящих заявок не нашли." : `Удалено заявок: ${r.erased}.`];
  if (r.unreadable > 0) parts.push(`Не удалось проверить заявок: ${r.unreadable} (контакт не расшифровался): удалите их из списка вручную.`);
  if (r.incomplete) parts.push("Поиск остановлен предохранителем: просмотрены не все заявки. Повторите поиск, пока ответ не придет без этого предупреждения.");
  parts.push(`С получения отзыва прошло рабочих дней: ${r.working_days} из ${limit}${r.overdue ? ": срок нарушен, запишите причину" : ""}.`);
  return parts.join(" ");
}

export function stopMailText(r: LeadMailStop, email: string): string {
  const parts = [r.stopped > 0
    ? `Готово: советы и предложения на ${email} больше не придут. Заявки остались.`
    : `Подписки с почтой ${email} не нашли, выключать нечего.`];
  if (r.unreadable > 0) parts.push(`Не удалось проверить заявок: ${r.unreadable} (почта не расшифровалась). Сообщите разработчику.`);
  return parts.join(" ");
}

const stopErrorText = (e: unknown) =>
  e instanceof ApiRequestError && e.code === "bad_contact" ? "Проверьте почту: нужен адрес вида имя@сайт.ru." : leadErrorText(e);

function useActivePanel() {
  const active = useRef(false);
  useLayoutEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  return active;
}

/** Сбор контактов: чего не хватает, включение для версии согласия (только суперадмин), выключение. */
export function ConsentCard({ consent, onChanged, onReauth, busy, setBusy, onRejected }: {
  consent: AuditConsent; onChanged: (c: AuditConsent) => void; onReauth: () => void;
  busy: boolean; setBusy: (value: boolean) => void; onRejected: (e: unknown) => void;
}) {
  const api = useApi();
  const active = useActivePanel();
  const [version, setVersion] = useState("");
  const [checked, setChecked] = useState<string[]>([]);
  const [error, setError] = useState<unknown>(null);
  const allChecked = consent.checklist.length > 0 && consent.checklist.every((c) => checked.includes(c.key));
  const ready = consent.key_ready && consent.retention_fresh && CONSENT_VERSION_RE.test(version) && allChecked;

  async function enable(e: FormEvent) {
    e.preventDefault();
    if (busy || !consent.can_edit || !ready) return;
    setBusy(true);
    setError(null);
    try {
      const changed = await api.setAuditConsent(version, checked);
      if (!active.current) return;
      onChanged(changed);
      setChecked([]);
    } catch (err) {
      if (!active.current) return;
      onRejected(err);
      setError(err);
    } finally {
      if (active.current) setBusy(false);
    }
  }
  async function disable() {
    if (busy || !consent.can_edit || !consent.enabled) return;
    setBusy(true);
    setError(null);
    try {
      const changed = await api.disableAuditConsent();
      if (active.current) onChanged(changed);
    } catch (err) {
      if (!active.current) return;
      onRejected(err);
      setError(err);
    } finally {
      if (active.current) setBusy(false);
    }
  }

  return (
    <section className="card stack" aria-labelledby="leads-consent-h">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="leads-consent-h">Сбор контактов</h2>
        {consent.enabled ? <Badge tone="warn">Включен, версия согласия {consent.version}</Badge> : <Badge>Выключен</Badge>}
      </div>
      <p className="small faint" style={{ margin: 0 }}>
        Контакты хранятся в зашифрованном виде до {consent.retention_days} дней. Каждый показ контакта и скачивание отчета менеджером фиксируются в журнале.
      </p>
      <ul className="stack small" style={{ listStyle: "none", margin: 0, padding: 0 }}>
        <li>{consent.key_ready ? "Ключ шифрования на сервере задан." : "Ключа шифрования на сервере нет: контакты хранить нельзя."}</li>
        <li>
          {consent.retention_fresh
            ? `Очистка по сроку хранения работает: последний прогон ${fmtDateTime(consent.retention_last_run)}.`
            : `Очистка по сроку хранения не отрабатывала последние 48 часов (последний прогон: ${fmtDateTime(consent.retention_last_run)}).`}
        </li>
        <li>Версия согласия: {consent.source === "setting" ? "задана настройкой в админке" : "не задана"}.</li>
      </ul>
      {consent.env_ignored && (
        <Banner kind="info">На сервере осталась старая настройка версии согласия: она сбор не включает, включение только здесь.</Banner>
      )}
      {!consent.can_edit && <Banner kind="info">Включать и выключать сбор контактов может только суперадмин.</Banner>}
      {consent.can_edit && (
        <form className="stack" onSubmit={(e) => void enable(e)} aria-label="Включить сбор контактов">
          <div className="field" style={{ maxWidth: 320 }}>
            <label htmlFor="consent-version">Версия текста согласия (дата, как на сайте)</label>
            <input id="consent-version" className="input" inputMode="numeric" placeholder="2026-12-10" value={version} onChange={(e) => setVersion(e.target.value.trim())} />
          </div>
          <fieldset className="stack" style={{ border: 0, padding: 0, margin: 0 }}>
            <legend className="small">Подтверждаю, что выполнено:</legend>
            {consent.checklist.map((c) => (
              <label key={c.key} className="row small" style={{ alignItems: "flex-start", gap: 8 }}>
                <input
                  type="checkbox"
                  checked={checked.includes(c.key)}
                  onChange={(e) => setChecked((old) => (e.target.checked ? [...old, c.key] : old.filter((k) => k !== c.key)))}
                />
                <span>{c.text}</span>
              </label>
            ))}
          </fieldset>
          <div className="row">
            <button className="btn admin" type="submit" disabled={busy || !ready}>
              {consent.enabled ? "Сменить версию согласия" : "Включить сбор контактов"}
            </button>
            {consent.enabled && (
              <button className="btn" type="button" disabled={busy} onClick={() => void disable()}>
                Выключить сбор
              </button>
            )}
          </div>
          <p className="small faint" style={{ margin: 0 }}>
            Включение пишется в журнал действий. Выключить сбор можно в любой момент: уже собранные заявки остаются и удаляются по сроку.
          </p>
        </form>
      )}
      {error !== null &&
        (isReauth(error) || needsReauth(consent.fresh_until) ? (
          <TotpReauth text={TEAM_REAUTH_TEXT} onDone={() => { setError(null); onReauth(); }} />
        ) : (
          <Banner kind="crit">{leadErrorText(error)}</Banner>
        ))}
    </section>
  );
}

/** Отзыв согласия: человек написал «удалите мои данные» и назвал контакт. Удаляет все его заявки. */
export function RevokeCard({ limit, onStart, onDone, onRejected }: {
  limit: number; onStart: () => void; onDone: (message: string) => void; onRejected: (e: unknown) => void;
}) {
  const api = useApi();
  const active = useActivePanel();
  const [kind, setKind] = useState<LeadContactKind>("telegram");
  const [value, setValue] = useState("");
  const [received, setReceived] = useState(todayIso());
  const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function run() {
    setBusy(true);
    setError(null);
    onStart();
    try {
      const r = await api.eraseAuditLeadsByContact(kind, value, received);
      if (!active.current) return;
      setValue("");
      setAsk(false);
      onDone(eraseText(r, limit));
    } catch (err) {
      if (!active.current) return;
      onRejected(err);
      setError(err);
    } finally {
      if (active.current) setBusy(false);
    }
  }
  return (
    <section className="set set-group" aria-labelledby="leads-revoke-h">
      <details className="set-row">
        <summary className="set-head set-only">
          <span>
            <h2 id="leads-revoke-h" className="set-name">Отзыв согласия</h2>
            <span className="small muted">Человек просит удалить свои заявки. Срок: {limit} рабочих дней с получения отзыва.</span>
          </span>
        </summary>
        <div className="set-body stack">
          <p className="small faint" style={{ margin: 0 }}>
            Человек написал, что отзывает согласие. Назовите его контакт, и все его заявки будут удалены безвозвратно.
          </p>
          <form
            className="row"
            style={{ alignItems: "flex-end", flexWrap: "wrap" }}
            onSubmit={(e) => {
              e.preventDefault();
              setAsk(true);
            }}
          >
            <div className="field">
              <label htmlFor="revoke-kind">Тип контакта</label>
              <select id="revoke-kind" className="input" value={kind} onChange={(e) => setKind(e.target.value as LeadContactKind)}>
                <option value="telegram">Telegram</option>
                <option value="phone">Телефон</option>
                <option value="email">Почта</option>
              </select>
            </div>
            <div className="field">
              <label htmlFor="revoke-value">Контакт</label>
              <input id="revoke-value" className="input" value={value} placeholder={{ telegram: "@имя", phone: "+79990000000", email: "имя@сайт.ru" }[kind]} maxLength={254} onChange={(e) => setValue(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="revoke-date">Отзыв получен</label>
              <input id="revoke-date" className="input" type="date" value={received} max={todayIso()} onChange={(e) => setReceived(e.target.value)} />
            </div>
            <button className="btn" type="submit" disabled={busy || !value.trim() || !received}>
              Найти и удалить
            </button>
          </form>
          {ask && (
            <Banner kind="warn">
              Удалить все заявки с этим контактом? Это нельзя отменить.
              <span className="row" style={{ marginTop: 10 }}>
                <button className="btn danger sm" type="button" disabled={busy} onClick={() => void run()}>
                  Да, удалить
                </button>
                <button className="btn sm" type="button" disabled={busy} onClick={() => setAsk(false)}>
                  Отмена
                </button>
              </span>
            </Banner>
          )}
          {error !== null && <Banner kind="crit">{leadErrorText(error)}</Banner>}
        </div>
      </details>
      <StopMail onStart={onStart} onDone={onDone} onRejected={onRejected} />
    </section>
  );
}

/** Отказ от советов и предложений письмом на info@: заявки и контакт остаются. */
function StopMail({ onStart, onDone, onRejected }: { onStart: () => void; onDone: (message: string) => void; onRejected: (e: unknown) => void }) {
  const api = useApi();
  const active = useActivePanel();
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function run(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    onStart(); // итог прошлого действия не должен стоять рядом с отказом нового
    try {
      const r = await api.stopAuditLeadMail(email.trim());
      if (!active.current) return;
      setEmail("");
      onDone(stopMailText(r, email.trim()));
    } catch (err) {
      if (!active.current) return;
      onRejected(err);
      setError(err);
    } finally {
      if (active.current) setBusy(false);
    }
  }
  return (
    <details className="set-row">
      <summary className="set-head set-only">
        <span>
          <h2 className="set-name">Отписка от писем</h2>
          <span className="small muted">Человек просит не присылать советы и предложения. Его заявки остаются.</span>
        </span>
      </summary>
      <div className="set-body stack">
        <form className="row" style={{ alignItems: "flex-end", flexWrap: "wrap" }} onSubmit={(e) => void run(e)}>
          <div className="field">
            <label htmlFor="stop-mail">Почта человека</label>
            <input id="stop-mail" className="input" value={email} placeholder="имя@сайт.ru" maxLength={254} onChange={(e) => setEmail(e.target.value)} />
          </div>
          <button className="btn" type="submit" disabled={busy || !email.trim()}>Отписать</button>
        </form>
        {error !== null && <Banner kind="crit">{stopErrorText(error)}</Banner>}
      </div>
    </details>
  );
}
