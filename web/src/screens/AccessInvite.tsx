import { useEffect, useRef, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import { activeProject } from "../api/project";
import type { AccessLink, AccessLinkStatus } from "../api/types";
import { useMe } from "../auth/session";
import { isOwner } from "../roles";
import { qrMatrix, qrPath } from "../qr/matrix";

const labels: Record<AccessLinkStatus, string> = {
  pending: "Ожидаем клиента",
  waiting: "Ожидаем подтверждения",
  connected: "Подключено",
  skipped: "Пропущено клиентом",
  failed: "Ошибка подключения",
  missing: "Не подключено",
};

export function siteDomain(url: string | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return ["https:", "http:"].includes(parsed.protocol) && !parsed.username && !parsed.password
      ? parsed.hostname.toLowerCase() : null;
  } catch {
    return null;
  }
}

export function invitationMessage(domain: string, url: string): string {
  return `Здравствуйте! Для подключения аналитики сайта ${domain} откройте ссылку и подтвердите доступ в Яндексе или Google. Регистрация в Echo AI не нужна. ${url}`;
}

function safeInviteUrl(value: string | undefined): string | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    if (url.protocol !== "https:" || url.username || url.password) return null;
    return url.href;
  } catch {
    return null;
  }
}

function InviteQr({ url }: { url: string }) {
  let matrix: boolean[][];
  try {
    matrix = qrMatrix(url);
  } catch {
    return <p role="alert">Не удалось построить QR-код. Используйте ссылку.</p>;
  }
  const size = matrix.length + 8;
  return <svg role="img" aria-label="QR-код приглашения" viewBox={`0 0 ${size} ${size}`} width="240" height="240" style={{ maxWidth: "100%", height: "auto" }} shapeRendering="crispEdges">
    <rect width={size} height={size} fill="white" />
    <path d={qrPath(matrix)} fill="black" />
  </svg>;
}

export default function AccessInvite() {
  const me = useMe();
  const domain = siteDomain(me.site?.url);
  if (!isOwner(me) || me.support || !domain) return null;
  return <InviteCard key={`${me.client.id}|${domain}`} project={me.client.id} domain={domain} />;
}

function InviteCard({ project, domain }: { project: string; domain: string }) {
  const api = useApi();
  const [data, setData] = useState<AccessLink | null>(null);
  const [url, setUrl] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [otherGoogleEmail, setOtherGoogleEmail] = useState(false);
  const [googleEmail, setGoogleEmail] = useState("");
  const [form, setForm] = useState(false);
  const [confirm, setConfirm] = useState<"revoke" | "reissue" | null>(null);
  const [showQr, setShowQr] = useState(false);
  const [showMessage, setShowMessage] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const alive = useRef(false);
  const sequence = useRef(0);
  const working = useRef(false);
  const expiry = useRef<string | null>(null);

  function validScope() {
    return alive.current && activeProject() === project;
  }

  useEffect(() => {
    alive.current = true;
    const refresh = async () => {
      if (!validScope() || working.current || document.visibilityState === "hidden") return;
      const mine = ++sequence.current;
      try {
        const result = await api.getAccessLink();
        if (!validScope() || mine !== sequence.current) return;
        if (result.domain.toLowerCase() !== domain) throw new Error("domain");
        if (!result.active || expiry.current !== result.expires_at) {
          setUrl(null);
          setShowQr(false);
          setShowMessage(false);
        }
        expiry.current = result.expires_at;
        setData(result);
        setError(null);
      } catch {
        if (validScope() && mine === sequence.current) setError("Не удалось проверить приглашение. Попробуйте еще раз.");
      }
    };
    void refresh();
    const interval = window.setInterval(() => void refresh(), 15000);
    const onVisible = () => { if (document.visibilityState === "visible") void refresh(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      alive.current = false;
      ++sequence.current;
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", onVisible);
    };
    // Проект и домен фиксированы ключом компонента.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, project, domain]);

  async function issue(event: FormEvent) {
    event.preventDefault();
    if (!validScope() || working.current) return;
    working.current = true;
    ++sequence.current;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const result = await api.issueAccessLink({ email: email.trim(), domain, ...(otherGoogleEmail ? { google_email: googleEmail.trim() } : {}) });
      if (!validScope()) return;
      const link = safeInviteUrl(result.url);
      if (result.domain.toLowerCase() !== domain || !result.active || !link) throw new Error("invalid");
      expiry.current = result.expires_at;
      setData(result);
      setUrl(link);
      setForm(false);
      setConfirm(null);
      setShowQr(false);
      setShowMessage(false);
      setNotice("Приглашение создано. Скопируйте ссылку сейчас.");
    } catch {
      if (validScope()) setError("Не удалось создать приглашение. Проверьте данные и повторите попытку.");
    } finally {
      working.current = false;
      if (validScope()) setBusy(false);
    }
  }

  async function revoke() {
    if (!validScope() || working.current) return;
    working.current = true;
    ++sequence.current;
    setBusy(true);
    setError(null);
    try {
      const result = await api.revokeAccessLink(domain);
      if (!validScope()) return;
      if (result.domain.toLowerCase() !== domain) throw new Error("domain");
      expiry.current = result.expires_at;
      setData(result);
      setUrl(null);
      setShowQr(false);
      setShowMessage(false);
      setConfirm(null);
      setNotice("Приглашение отозвано.");
    } catch {
      if (validScope()) setError("Не удалось отозвать приглашение.");
    } finally {
      working.current = false;
      if (validScope()) setBusy(false);
    }
  }

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      if (validScope()) setNotice("Скопировано.");
    } catch {
      if (validScope()) {
        setShowMessage(true);
        setNotice("Копирование недоступно. Выделите текст и скопируйте вручную.");
      }
    }
  }

  function startIssue() {
    setNotice(null);
    setError(null);
    setConfirm(null);
    setForm(true);
  }

  return <section className="card stack" aria-labelledby="access-invite-title">
    <h2 id="access-invite-title">Запросить доступы у клиента</h2>
    <p>Сайт: <strong>{domain}</strong>. Клиент сам подтвердит доступ по персональной ссылке.</p>
    {error && <p role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {!data && !error && <p role="status">Проверяем приглашение…</p>}
    {data && <>
      <ul>
        <li>Яндекс — {labels[data.yandex] ?? "Нет данных"}</li>
        <li>Google — {labels[data.google] ?? "Нет данных"}</li>
      </ul>
      {data.active && data.expires_at && <p>Действует до {new Date(data.expires_at).toLocaleString("ru-RU")}</p>}
      {data.active && !url && <p>Для получения новой ссылки перевыпустите приглашение. Старая ссылка перестанет действовать.</p>}
      {url && data.active && <>
        <label>Ссылка приглашения<input readOnly value={url} onFocus={(event) => event.currentTarget.select()} /></label>
        <div className="row">
          <button type="button" className="btn" onClick={() => void copy(url)}>Скопировать ссылку</button>
          <button type="button" className="btn" aria-expanded={showQr} onClick={() => setShowQr(!showQr)}>{showQr ? "Скрыть QR-код" : "Показать QR-код"}</button>
          <button type="button" className="btn" aria-expanded={showMessage} onClick={() => setShowMessage(!showMessage)}>Текст сообщения</button>
        </div>
        {showQr && <InviteQr url={url} />}
        {showMessage && <div className="stack">
          <textarea readOnly aria-label="Сообщение клиенту" value={invitationMessage(domain, url)} onFocus={(event) => event.currentTarget.select()} />
          <button type="button" className="btn" onClick={() => void copy(invitationMessage(domain, url))}>Скопировать сообщение</button>
        </div>}
      </>}
      {data.active && !form && !confirm && <div className="row">
        <button type="button" className="btn" disabled={busy} onClick={() => setConfirm("reissue")}>Перевыпустить</button>
        <button type="button" className="btn" disabled={busy} onClick={() => setConfirm("revoke")}>Отозвать</button>
      </div>}
      {!data.active && !form && <button type="button" className="btn" disabled={busy} onClick={startIssue}>Запросить доступы</button>}
      {confirm && <div className="stack">
        <p>{confirm === "revoke" ? "Отозвать приглашение? Ссылка перестанет действовать." : "Перевыпустить приглашение? Старая ссылка перестанет действовать после выпуска новой."}</p>
        <div className="row">
          <button type="button" className="btn" disabled={busy} onClick={() => confirm === "revoke" ? void revoke() : startIssue()}>{confirm === "revoke" ? "Подтвердить отзыв" : "Продолжить"}</button>
          <button type="button" className="btn" disabled={busy} onClick={() => setConfirm(null)}>Отмена</button>
        </div>
      </div>}
      {form && <form className="stack" onSubmit={(event) => void issue(event)}>
        <label>Почта клиента<input type="email" required maxLength={254} value={email} onChange={(event) => setEmail(event.target.value)} /></label>
        <small>Почта должна совпадать с подтвержденной почтой клиента у провайдера.</small>
        <label><input type="checkbox" checked={otherGoogleEmail} onChange={(event) => setOtherGoogleEmail(event.target.checked)} /> У Google другая почта</label>
        {otherGoogleEmail && <label>Почта Google<input type="email" required maxLength={254} value={googleEmail} onChange={(event) => setGoogleEmail(event.target.value)} /></label>}
        <div className="row">
          <button type="submit" className="btn primary" disabled={busy}>{busy ? "Создаем…" : "Создать приглашение"}</button>
          <button type="button" className="btn" disabled={busy} onClick={() => setForm(false)}>Отмена</button>
        </div>
      </form>}
    </>}
  </section>;
}
