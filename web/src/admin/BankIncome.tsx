import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { BankCode, BankIncome as Feed, BankPick } from "../api/types";
import { ConfirmOff } from "../ui/ConfirmOff";
import { Badge, Banner, toast } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
import { useHashAnchor } from "../ui/useHashAnchor";
import { fmtDateTime } from "./aiKeysModel";
import { isReauth, notifyBotErrorText } from "./notifyBotModel";
import TopicForm from "./TopicForm";

const POLL_MS = 3000;

/** Почему сообщения сейчас не приходят. null: все в порядке. */
export function bankProblem(f: Feed): string | null {
  if (!f.linked) return null; // без чата проверок нет, прежняя ошибка устарела
  if (f.error === "rejected") return "Банк не принимает токен. Выпустите новый и вставьте его через «Заменить токен банка».";
  if (f.error === "key_unreadable") return "Сохраненный токен не читается. Вставьте его заново.";
  if (f.error === "unavailable") return "Банк не ответил на последнюю проверку. Повторяем каждые 5 минут, приходы не потеряются.";
  if (f.error === "refused") return "Банк не дает выписку. Проверьте, что токену открыт просмотр выписки, или выпустите новый.";
  const lost = "Банк перестал давать выписку по одному из счетов ниже: о приходах на него мы не узнаем. Если вы сами закрыли счет, укажите его последний день: «Финансы», «Еще», «Счета и статьи».";
  if (f.error === "account_refused") return lost;
  if (f.error === "topic") return "Темы, куда пишет бот, больше нет или она закрыта. Приходы ждут: откройте тему или нажмите «Указать тему».";
  if (f.error === "telegram" && f.group) return "Telegram не принял сообщение о приходе. Повторяем каждые 5 минут. Проверьте, что в группе боту разрешено писать, и нажмите «Отправить проверку».";
  if (f.error === "telegram") return "Telegram не принял сообщение о приходе. Повторяем каждые 5 минут. Нажмите «Отправить проверку» или подключите чат заново.";
  const unclear = "Банк прислал операцию или ответ, которые мы не смогли разобрать: часть приходов может не прийти. Проверьте выписку в Т-Бизнесе и напишите разработчику.";
  if (f.error === "bad_answer") return unclear;
  if (f.error === "account_unclear") return `${lost} ${unclear}`;
  if (f.error === "tls") return "Не удалось проверить сертификат банка: приходы не читаются. Повторяем каждые 5 минут. Если не пройдет за час, напишите разработчику.";
  if (f.error) return "Банк ответил не так, как мы ждем: приходы могут не прийти. Напишите разработчику.";
  return null;
}

function accountProblem(a: Feed["accounts"][number]): string {
  if (a.error === "missing") return "счета больше нет в ответе банка";
  if (!a.last4) return "банк не назвал номер счета, приходы на него не видны";
  if (a.error === "bad_answer") return "не смогли разобрать выписку, приходы на него не видны";
  return "банк не дает выписку по этому счету";
}

/** Три независимые галочки счета: название колонки, подпись для читалок экрана. */
const COLUMNS: { id: keyof BankPick; title: string; label: string }[] = [
  { id: "keys", title: "Получать", label: "получать операции из банка" },
  { id: "show", title: "Показывать", label: "показывать в «Финансах»" },
  { id: "notify", title: "Писать", label: "писать о приходах в Telegram" },
];

function savedPick(accounts: Feed["accounts"]): BankPick {
  const keys = (on: (a: Feed["accounts"][number]) => boolean) => accounts.filter(on).map((a) => a.key);
  return { keys: keys((a) => a.picked), show: keys((a) => a.shown), notify: keys((a) => a.notify) };
}

/** Приходы на счет компании в Telegram: личный чат, группа или ее тема (Issue #1595). Токен живет только в поле формы, обратно сервер его не отдает. */
export default function BankIncome({ onReauth, botReady }: { onReauth: () => void; botReady: boolean }) {
  const api = useApi();
  const alive = useAlive();
  const [feed, setFeed] = useState<Feed | null>(null);
  const root = useRef<HTMLElement>(null);
  useHashAnchor("#bank", root, feed !== null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [token, setToken] = useState("");
  const [code, setCode] = useState<BankCode | null>(null);
  const [topic, setTopic] = useState(false); // открыто поле ссылки на тему
  const [confirmOff, setConfirmOff] = useState(false);
  const [pick, setPick] = useState<BankPick | null>(null); // несохраненные галочки счетов
  const [checked, setChecked] = useState<Feed["checked"] | null>(null);
  const [dropped, setDropped] = useState(false);

  const load = useCallback(async () => {
    try {
      const f = await api.getBankIncome();
      if (!alive.current) return null;
      setFeed(f);
      setLoadError(null);
      return f;
    } catch (e) {
      if (alive.current) setLoadError(notifyBotErrorText(e));
      return null;
    }
  }, [api, alive]);
  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!code) return;
    const timer = window.setInterval(() => {
      void load().then((f) => {
        if (!alive.current) return;
        if (Date.now() > Date.parse(code.expires_at)) {
          setCode(null);
          setNotice("Время ссылки вышло. Если чат не подключился, получите новую ссылку.");
        } else if (f?.linked && !f.code_pending) {
          setCode(null);
          toast("Чат для приходов подключен");
        }
      });
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [code, load, alive]);

  async function act(work: () => Promise<void>) {
    setBusy(true);
    setNotice(null);
    try {
      await work();
    } catch (e) {
      if (!alive.current) return;
      if (isReauth(e)) {
        onReauth();
        setNotice("Подтвердите вход кодом из приложения в плашке вверху страницы и повторите.");
      } else setNotice(notifyBotErrorText(e));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  const save = (ev: FormEvent) => {
    ev.preventDefault();
    if (!token.trim()) return setNotice("Вставьте токен банка.");
    void act(async () => {
      const f = await api.setBankToken(token.trim());
      if (!alive.current) return;
      setToken("");
      setEditing(false);
      setFeed(f);
      setChecked(f.checked ?? null);
      setDropped(f.chat_dropped === true);
      setPick(null);
      toast("Токен банка сохранен");
    });
  };

  const toTopic = (link: string) => void act(async () => {
    const f = await api.setBankTopic(link);
    if (!alive.current) return;
    setFeed(f);
    setTopic(false);
    toast(f.topic === null ? "Бот пишет в общий чат группы" : "Тема сохранена");
  });

  const problem = feed ? bankProblem(feed) : null;
  const saved = savedPick(feed?.accounts ?? []);
  const picked = pick ?? saved;
  const pickChanged = COLUMNS.some(({ id }) => picked[id].length !== saved[id].length || picked[id].some((k) => !saved[id].includes(k)));
  const empty = !picked.keys.length || !picked.show.length;
  const stale = picked.show.some((k) => !picked.keys.includes(k)); // в отчетах есть счет, чьих новых операций не будет
  const silent = feed?.linked === true && feed.accounts.length > 0 && !saved.notify.length;
  const on = feed?.configured === true && feed.linked;
  const showForm = feed !== null && (!feed.configured || editing);
  return (
    <section ref={root} className="card stack page-anchor" aria-labelledby="bi-h">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="bi-h">Приходы на счет</h2>
        {feed && <Badge tone={problem ? "crit" : on && !silent ? "ok" : undefined}>{problem ? "Есть ошибка" : silent ? "Без сообщений" : on ? "Включены" : "Не подключены"}</Badge>}
      </div>
      <p className="small muted">Бот пишет в Telegram, когда на счет в Т-Банке приходят деньги, кроме переводов между своими счетами. Операции счетов с галочками «Получать» и «Показывать» сами попадают в <Link to="/admin/finance/transactions">«Финансы»</Link>, их видят все, кому открыт этот раздел.</p>
      {loadError && (
        <Banner kind="warn">
          {loadError} <button className="btn sm" type="button" onClick={() => void load()}>Повторить</button>
        </Banner>
      )}
      {feed && !botReady && <Banner kind="info">Сначала добавьте бота выше: без него сообщения не уходят.</Banner>}
      {problem && <Banner kind="crit">{problem}</Banner>}
      {notice && <Banner kind="crit">{notice}</Banner>}

      {feed?.configured && (
        <>
          <fieldset className="stack plain-set">
            <legend className="small muted">Что делать с каждым счетом: получать операции из банка, показывать в «Финансах», писать о приходах в Telegram</legend>
            <table className="pick-table">
              <thead><tr><th scope="col">Счет</th>{COLUMNS.map((c) => <th scope="col" key={c.id}>{c.title}</th>)}</tr></thead>
              <tbody>
                {feed.accounts.map((a) => {
                  const name = `${a.name}${a.last4 && `, …${a.last4}`}`;
                  return (
                    <tr key={a.key}>
                      <th scope="row">{name}{(a.picked || a.notify) && a.error && ` (${accountProblem(a)})`}</th>
                      {COLUMNS.map(({ id, label }) => (
                        <td key={id}>
                          <label><input type="checkbox" aria-label={`${name}: ${label}`} checked={picked[id].includes(a.key)} disabled={busy}
                            onChange={(e) => setPick({ ...picked, [id]: e.target.checked ? [...picked[id], a.key] : picked[id].filter((k) => k !== a.key) })} /></label>
                        </td>
                      ))}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </fieldset>
          {pickChanged && (
            <div className="stack">
              <p className="small muted">Полученные операции, разметка и связи с оплатами сохраняются при любом выборе. Если показывать один счет, его движение увидят те, кому открыт раздел «Прибыль и счет Echo AI».</p>
              {empty && <p className="small">Отметьте хотя бы один счет в «Получать» и в «Показывать».</p>}
              {!empty && stale && <p className="small">Счет без «Получать» останется в отчетах без новых операций, и отчеты будут неполными.</p>}
              <div className="row">
                <button type="button" className="btn admin sm" disabled={busy || empty} onClick={() => void act(async () => {
                  const f = await api.setBankAccounts(picked);
                  if (!alive.current) return;
                  setFeed(f);
                  setPick(null);
                  setChecked(null);
                  toast("Выбор счетов сохранен");
                })}>Сохранить выбор</button>
                <button type="button" className="btn ghost sm" disabled={busy} onClick={() => setPick(null)}>Отмена</button>
              </div>
            </div>
          )}
          {dropped && !feed.linked && (
            <Banner kind="warn">Это счета другой компании. Прежний чат отключен, показ плательщика выключен: подключите чат заново.</Banner>
          )}
          {checked && (
            <Banner kind={checked.shape ? "warn" : "info"}>
              Проверка чтения: приходов за последние 7 дней {checked.incomes}. Сверьте с Т-Бизнесом, свои переводы не считаются.
              {checked.shape && ` ${checked.unclear ? `Операций, которые не смогли разобрать: ${checked.unclear}.` : "Выписку по одному из счетов не смогли разобрать."} Пришлите разработчику снимок этой строки, сумм и номеров в ней нет: ${checked.shape}`}
            </Banner>
          )}
          {!feed.linked && feed.missed_since && (
            <Banner kind="warn">Чат отключен. Приходы с {fmtDateTime(feed.missed_since)} в Telegram не придут, даже когда вы подключите чат снова. Смотрите их в Т-Бизнесе или в <Link to="/admin/finance/transactions">«Финансах»</Link>.</Banner>
          )}
          {feed.linked && (
            <p className="small">{!feed.group ? "Бот пишет в личный чат." : feed.topic === null ? "Бот пишет в общий чат группы." : `Бот пишет в тему № ${feed.topic} группы.`}</p>
          )}
          {feed.linked && feed.group && topic && (
            <TopicForm topic={feed.topic} busy={busy} note="Команда /stop от любого участника группы отключит приходы."
              onSave={toTopic} onCancel={() => { setTopic(false); setNotice(null); }} />
          )}
          {on && <p className="small muted">{feed.ok_at ? `Проверено ${fmtDateTime(feed.ok_at)}.` : "Первая проверка пройдет в течение 5 минут. Придут приходы с этой минуты. Если банк не указывает время, то все сегодняшние."}</p>}
          <label className="check-row">
            <input type="checkbox" checked={feed.show_payer} disabled={busy} onChange={(e) => {
              const next = e.target.checked;
              void act(async () => {
                const f = await api.setBankShowPayer(next);
                if (alive.current) setFeed(f);
              });
            }} />
            <span>Писать, кто заплатил и за что. Telegram зарубежный сервис, поэтому имена людей и ИП туда не пишем: их видно в «Финансах».{feed.group && feed.linked && " Их увидят все участники группы."}</span>
          </label>
        </>
      )}

      {showForm && (
        <form className="stack" onSubmit={save} noValidate aria-label="Токен банка">
          <div className="field">
            <label htmlFor="bi-token">Токен Т-Банка</label>
            <input id="bi-token" type="password" className="input" value={token} onChange={(e) => setToken(e.target.value)}
              autoComplete="new-password" spellCheck={false} data-lpignore="true" data-1p-ignore="true" aria-describedby="bi-token-h" />
            <span id="bi-token-h" className="hint">
              <span>
                Т-Бизнес, «Интеграции», T-API, «Выпустить токен». Разрешите только просмотр счетов и выписки, не платежи.
                {feed.server_ip && <> Банк спросит IP-адрес: это адрес сервера Echo AI <b>{feed.server_ip}</b>, а не ваш.</>} Токен никому не пересылайте: вставьте только сюда.
              </span>
            </span>
          </div>
          <div className="row">
            <button type="submit" className="btn admin" disabled={busy}>{busy ? "Проверяем…" : "Подключить банк"}</button>
            {feed.configured && (
              <button type="button" className="btn ghost" disabled={busy} onClick={() => { setEditing(false); setToken(""); setNotice(null); }}>Отмена</button>
            )}
          </div>
        </form>
      )}

      {code && (
        <Banner kind="info">
          <span className="row">
            <a className="btn sm" href={code.link} target="_blank" rel="noreferrer noopener">В личный чат</a>
            <a className="btn sm" href={code.group_link} target="_blank" rel="noreferrer noopener">В группу</a>
            <button className="btn ghost sm" type="button" onClick={() => setCode(null)}>Отмена</button>
          </span>
          <span className="small" style={{ display: "block", marginTop: 10 }}>Личный чат: нажмите Start. Группа: выберите ее в Telegram, суммы увидят все участники. Затем вернитесь сюда: чат появится сам, тему группы укажете здесь же.</span>
        </Banner>
      )}
      {confirmOff && (
        <ConfirmOff busy={busy} working={busy} onNo={() => setConfirmOff(false)} onYes={() => void act(async () => {
          await api.removeBankIncome();
          if (!alive.current) return;
          setConfirmOff(false);
          setCode(null);
          await load();
          toast("Сообщения о приходах отключены");
        })}>
          <b>Отключить сообщения о приходах?</b> Токен банка будет стерт на сервере, новые операции перестанут попадать в «Финансы» (прежние останутся). Чтобы включить снова, его нужно вставить заново.
        </ConfirmOff>
      )}
      {feed?.configured && !showForm && !code && !confirmOff && (
        <div className="row">
          <button className={feed.linked ? "btn sm" : "btn admin sm"} disabled={busy || !botReady} onClick={() => void act(async () => {
            const c = await api.issueBankCode();
            if (!alive.current) return;
            setCode(c);
            setTopic(false);
          })}>{feed.linked ? "Подключить другой чат" : "Подключить чат"}</button>
          {feed.linked && feed.group && !topic && (
            <button className="btn sm" disabled={busy || !botReady} onClick={() => { setTopic(true); setNotice(null); }}>{feed.topic === null ? "Указать тему" : "Сменить тему"}</button>
          )}
          {feed.linked && (
            <button className="btn sm" disabled={busy} onClick={() => void act(async () => {
              const r = await api.testBankChat();
              if (!alive.current) return;
              if (r.sent) toast("Проверочное сообщение отправлено: посмотрите в Telegram");
              else setNotice(!feed.group ? "Telegram не принял сообщение. Подключите чат заново." : `Telegram не принял сообщение. Проверьте, что бот в группе и ему разрешено писать${feed.topic === null ? "." : ", а тема открыта."}`);
            })}>Отправить проверку</button>
          )}
          <button className="btn sm" disabled={busy} onClick={() => { setEditing(true); setNotice(null); }}>Заменить токен банка</button>
          <button className="btn sm danger" disabled={busy} onClick={() => setConfirmOff(true)}>Отключить</button>
        </div>
      )}
    </section>
  );
}
