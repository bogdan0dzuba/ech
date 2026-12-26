import { useId, useState } from "react";
import { useApi } from "../../api/context";
import { ApiRequestError, type DomainMoveRequest, type DomainMoveTarget } from "../../api/types";
import { Banner, useAsync } from "../../ui/kit";
import { TotpReauth } from "../Totp";

type Props = { id: string; url: string };
type Action = "prepare" | "activate" | "cancel";
const reasons = {
  relocation: "Сайт переехал",
  correction: "Исправление ошибки в домене",
  new_site: "Новый сайт",
};
const confirms = {
  prepare: "Подтвердить создание",
  activate: "Подтвердить выдачу доступа",
  cancel: "Подтвердить отмену",
};
const buttonStyle = { whiteSpace: "normal", height: "auto", minHeight: 44, maxWidth: "100%" } as const;

function domain(value: string) {
  if (!value || /[\s/:@?#\\%]/.test(value)) return "";
  try {
    const host = new URL("https://" + value).hostname.toLowerCase().replace(/\.$/, "");
    return host.length <= 200 && /^([a-z0-9-]{1,63}\.)+[a-z0-9-]{2,63}$/.test(host)
      && !/(\.\d+|\.local|\.localhost|\.internal)$/.test(host) ? host : "";
  } catch {
    return "";
  }
}

// Для запроса всегда используется точный адрес сервера, отображение приходит отдельно.
function Address({ value, display }: { value: string; display?: string }) {
  return <>{display || value}{display && display !== value && <span className="small muted"> ({value})</span>}</>;
}

type DisplayTarget = DomainMoveTarget & { display_url?: string };

function sameDomain(url: string, host: string) {
  try {
    return new URL(url).hostname.toLowerCase().replace(/\.$/, "").replace(/^www\./, "") === host.replace(/^www\./, "");
  } catch {
    return true;
  }
}

function failure(code: string) {
  switch (code) {
    case "social_url": return "Это страница в соцсети, а нужен домен сайта.";
    case "bad_url": return "Укажите другой публичный домен без пути, порта и параметров.";
    case "project_exists": return "У владельца уже есть проект или подготовленная карточка с таким доменом.";
    case "project_limit": return "Достигнут лимит проектов владельца.";
    case "confirmation_required": return "Проверьте адреса и подтвердите действие еще раз.";
    case "payment_required": return "Доступ не выдан. Проверьте платный тариф и покрытие оплатой с начала договора по сегодня в новой карточке.";
    case "service_hold": return "Доступ не выдан. Работы по новой карточке приостановлены. Проверьте состояние договора и снимите приостановку штатным способом.";
    case "domain_move_pending": return "Другой сотрудник уже подготовил переход. Обновите данные.";
    case "source_changed": return "Адрес исходного сайта изменился. Откройте карточку заново.";
    case "owner_unavailable": return "Состав владельцев изменился. Проверьте исходную карточку.";
    case "mode_changed": return "Режим работы изменился. Обновите данные.";
    case "not_found":
    case "project_unavailable": return "Карточка недоступна или переход уже завершен. Обновите данные.";
    default: return "Не удалось подтвердить результат. Обновите данные перед повтором.";
  }
}

const cancelReasons = {
  client_request: "По просьбе клиента",
  duplicate: "Дубликат",
  error: "Ошибка подготовки",
  other: "Другая причина",
} as const;

export default function DomainMove({ id, url }: Props) {
  const api = useApi();
  if (!api.getDomainMove) return null;
  // Смена карточки или ее адреса сбрасывает ввод, подтверждение и ответы прежних запросов.
  return <Loaded key={JSON.stringify([id, url])} id={id} url={url} />;
}

function Loaded({ id, url }: Props) {
  return <MoveState id={id} url={url} q={useDomainMove(id)} />;
}

/** Есть ли у сайта подготовленный переход: карточка по нему решает, где стоит блок. null: права нет, запроса нет. */
export function useDomainMove(id: string | null) {
  const api = useApi();
  return useAsync(() => (id !== null && api.getDomainMove ? api.getDomainMove(id) : Promise.resolve(null)), [api, id]);
}

const closed = (e: Error) => e instanceof ApiRequestError && [401, 403, 404].includes(e.status);

/** Переход ждет человека: подготовлен или проверка не удалась и есть ли он, неизвестно. */
export const moveWaits = (q: ReturnType<typeof useDomainMove>) => (q.status === "ready" ? q.data?.pending != null : q.status === "error" && !closed(q.error));

export function MoveState({ id, url, q }: Props & { q: ReturnType<typeof useDomainMove> }) {
  if (q.status === "loading") return null;
  if (q.status === "error") {
    if (closed(q.error)) return null;
    return <button type="button" className="btn sm" style={buttonStyle} onClick={q.retry}>Повторить проверку перехода на другой домен</button>;
  }
  if (!q.data?.available && !q.data?.pending) return null;
  return <Controls id={id} url={url} sourceDisplay={(q.data as typeof q.data & { source_display_url?: string }).source_display_url} available={q.data.available} initial={q.data.pending} reload={q.retry} />;
}

function Controls({ id, url, sourceDisplay, available, initial, reload }: Props & {
  available: boolean; initial: DisplayTarget | null; sourceDisplay?: string; reload: () => void;
}) {
  const api = useApi();
  const panel = useId();
  const [open, setOpen] = useState(false);
  const [pending, setPending] = useState(initial);
  const [input, setInput] = useState("");
  const [reason, setReason] = useState<DomainMoveRequest["reason"] | "">("");
  const [cancelReason, setCancelReason] = useState<keyof typeof cancelReasons | "">("");
  const [ask, setAsk] = useState<Action | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState<{ action: "activate" | "cancel"; target: DisplayTarget } | null>(null);
  const host = domain(input.trim());
  const invalid = !host ? "Введите только имя домена, например example.ru."
    : sameDomain(url, host) ? "Укажите другой домен. Адреса с www и без него считаются одним сайтом." : "";
  const next = pending ? pending.url || "Карточка " + pending.id : "https://" + host;
  const newId = pending ? encodeURIComponent(pending.id) : "";
  const stale = error && !["payment_required", "service_hold", "bad_url", "social_url", "project_exists", "project_limit", "confirmation_required", "reauth_required"].includes(error);

  function review(action: Action | null) {
    setError("");
    if (action === "cancel") setCancelReason("");
    setAsk(action);
  }

  async function submit() {
    if (busy || !ask || stale || error === "reauth_required") return;
    setBusy(true);
    setError("");
    try {
      if (ask === "prepare") {
        if (!available || pending || invalid || !reason) return;
        const target = await api.prepareDomainMove(id, { expected_url: url, url: next, reason, confirmed: true });
        setPending(target);
      } else {
        if (!pending || (ask === "activate" && (!available || !pending.url))) return;
        const body = { expected_url: url, project_id: pending.id, url: pending.url, confirmed: true } as const;
        const target = ask === "activate" ? await api.activateDomainMove(id, body)
          : await api.cancelDomainMove(id, cancelReason ? { ...body, cancel_reason: cancelReason } : body);
        setDone({ action: ask, target });
        setPending(null);
      }
      setAsk(null);
    } catch (e) {
      const code = e instanceof ApiRequestError ? e.code : "network";
      setError(code);
      if (code !== "reauth_required") setAsk(null);
    } finally {
      setBusy(false);
    }
  }

  if (error === "section_closed" || error === "admin_only" || error === "account_changed") return null;
  return (
    <section className="stack" aria-label="Переход на другой домен" style={{ minWidth: 0, overflowWrap: "anywhere" }}>
      <div className="cl-action">
        <div>
          <b>Переход на другой домен</b>
          <p className="small muted">{pending ? <>Подготовлена отдельная карточка · {pending.url ? <Address value={pending.url} display={pending.display_url} /> : pending.id}</> : "Новый проект для владельца этого сайта."}</p>
        </div>
        <button type="button" className="btn sm" style={buttonStyle} aria-expanded={open} aria-controls={panel}
          disabled={busy} onClick={() => { setOpen(!open); setAsk(null); }}>
          {open ? "Свернуть" : pending ? "Проверить переход" : "Сменить домен"}
        </button>
      </div>
      <div id={panel} hidden={!open}>
        {open && <div className="stack">
          <Banner kind="warn">{url ? <>Прежний сайт <Address value={url} display={sourceDisplay} /> и работы по нему не останавливаются автоматически. При необходимости приостановите их отдельно.</> : <>Исходный сайт отсутствует. Выдача доступа невозможна, подготовку можно отменить.</>} Письмо клиенту не отправляется. До выдачи доступа не меняйте название и короткий адрес (slug) новой карточки. Изменение помешает выдаче.</Banner>
          {done ? <div role="status" className="stack">
            <p>{done.action === "activate" ? <>Владельцу выдан доступ к <Address value={done.target.url} display={done.target.display_url} />. Подключите интеграции заново.</>
              : "Подготовка отменена. Доступ не выдан. Карточка, договор и записи об оплатах сохранены."}</p>
            <a href={"/admin/clients/" + encodeURIComponent(done.target.id)}>Открыть карточку {done.target.url ? <Address value={done.target.url} display={done.target.display_url} /> : done.target.id}</a>
            <button type="button" className="btn" onClick={reload}>Обновить данные</button>
          </div> : <>
            {!stale && !pending && !ask && available && <>
              <p>Создайте отдельную карточку для единственного владельца исходного сайта. Доступ сразу не откроется. Тариф, оплаты, история, команда и источники не переносятся. Интеграции нужно подключить заново.</p>
              <label className="field">Новый домен
                <input className="input" style={{ minWidth: 0, width: "100%" }} autoComplete="off" autoCapitalize="none"
                  spellCheck={false} inputMode="url" maxLength={300} value={input} placeholder="example.ru"
                  aria-describedby={panel + "-hint"} aria-invalid={!!input && !!invalid}
                  onChange={(e) => { setInput(e.target.value); setError(""); }} />
              </label>
              <p id={panel + "-hint"} className="small muted">{input && invalid ? invalid : "Только имя домена без протокола, пути и параметров."}</p>
              <label className="field">Причина перехода
                <select className="input" style={{ minWidth: 0, width: "100%" }} value={reason}
                  onChange={(e) => setReason(e.target.value as typeof reason)}>
                  <option value="">Выберите причину</option>
                  {Object.entries(reasons).map(([v, text]) => <option key={v} value={v}>{text}</option>)}
                </select>
              </label>
              <button type="button" className="btn admin" style={buttonStyle} disabled={!!invalid || !reason} onClick={() => review("prepare")}>Подготовить карточку</button>
            </>}
            {!stale && pending && !ask && <>
              {available && pending.url ? <>
                <p role="status">Карточка <Address value={pending.url} display={pending.display_url} /> подготовлена. Доступ владельцу еще не выдан.</p>
                <ol className="stack">
                  <li><a href={"/admin/clients/" + newId} target="_blank" rel="noopener noreferrer">Назначьте тариф в новой карточке</a>: блок «Действия».</li>
                  <li><a href={"/admin/finance/payments/" + newId} target="_blank" rel="noopener noreferrer">Запишите фактическую оплату</a> за новый сайт.</li>
                  <li>Вернитесь сюда и выдайте доступ. Система проверит оплату. Интеграции подключите заново.</li>
                </ol>
                <p className="small muted">Ссылки открываются в новой вкладке. До выдачи доступа домен указан в названии проекта.</p>
                <button type="button" className="btn admin" style={buttonStyle} onClick={() => review("activate")}>Выдать доступ</button>
              </> : <p>{pending.url ? "Условия перехода изменились." : "Карточка изменена."} Выдать доступ нельзя. Можно только отменить подготовку.</p>}
              <button type="button" className="btn" style={buttonStyle} onClick={() => review("cancel")}>Отменить подготовку</button>
            </>}
            {ask && <>
              <p>Исходный сайт <b>{url ? <Address value={url} display={sourceDisplay} /> : "отсутствует"}</b></p>
              <p>Новый сайт <b><Address value={next} display={pending?.display_url || (!pending && host ? "https://" + input.trim().toLowerCase().replace(/\.$/, "") : undefined)} /></b></p>
              {ask === "prepare" && reason && <p>{reasons[reason]}. Создать отдельную карточку без доступа, тарифа и оплаты?</p>}
              {ask === "activate" && <p>Открыть единственному владельцу исходного сайта доступ к новому проекту после проверки оплаты?</p>}
              {ask === "cancel" && <>
                <p>Отменить подготовку без выдачи доступа? Карточка, договор и оплаты сохранятся.</p>
                <label className="field">Причина отмены (необязательно)
                  <select className="input" value={cancelReason} onChange={(e) => setCancelReason(e.target.value as typeof cancelReason)}>
                    <option value="">Не указана</option>
                    {Object.entries(cancelReasons).map(([v, label]) => <option key={v} value={v}>{label}</option>)}
                  </select>
                </label>
              </>}
              {error === "reauth_required" ? <TotpReauth onDone={() => setError("")} /> :
                <button type="button" className={ask === "cancel" ? "btn danger" : "btn admin"}
                  style={buttonStyle} disabled={busy} onClick={() => void submit()}>{busy ? "Сохраняем…" : confirms[ask]}</button>}
              <button type="button" className="btn ghost" style={buttonStyle} disabled={busy} onClick={() => review(null)}>Вернуться</button>
            </>}
            {error && error !== "reauth_required" && <Banner kind="crit">{failure(error)}</Banner>}
            {error === "not_found" && pending && <p>Отмена или выдача не подтверждена. Проверьте исходную и подготовленную карточки. <a href={"/admin/clients/" + newId}>Открыть подготовленную карточку</a></p>}
            {stale && (error === "source_changed" && url ? <a href={"/admin/clients/" + encodeURIComponent(id)}>Открыть исходную карточку заново</a>
              : <button type="button" className="btn" style={buttonStyle} onClick={reload}>Обновить данные</button>)}
          </>}
        </div>}
      </div>
    </section>
  );
}
