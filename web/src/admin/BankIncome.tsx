import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { BankCode, BankIncome as Feed } from "../api/types";
import { ConfirmOff } from "../ui/ConfirmOff";
import { Badge, Banner, toast } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
import { fmtDateTime } from "./aiKeysModel";
import { isReauth, notifyBotErrorText } from "./notifyBotModel";

const POLL_MS = 3000;

/** Почему сообщения сейчас не приходят. null: все в порядке. */
export function bankProblem(f: Feed): string | null {
  if (!f.linked) return null; // без чата проверок нет, прежняя ошибка устарела
  if (f.error === "rejected") return "Банк не принимает токен. Выпустите новый и вставьте его через «Заменить токен банка».";
  if (f.error === "key_unreadable") return "Сохраненный токен не читается. Вставьте его заново.";
  if (f.error === "unavailable") return "Банк не ответил на последнюю проверку. Повторяем каждые 5 минут, приходы не потеряются.";
  if (f.error === "refused") return "Банк не дает выписку. Проверьте, что токену открыт просмотр выписки, или выпустите новый.";
  const lost = "Банк перестал давать выписку по одному из счетов ниже: о приходах на него мы не узнаем. Если вы сами закрыли счет, ничего делать не нужно.";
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

/** Приходы на счет компании в Telegram: личный чат, группа или ее тема (Issue #1595). Токен живет только в поле формы, обратно сервер его не отдает. */
export default function BankIncome({ onReauth, botReady }: { onReauth: () => void; botReady: boolean }) {
  const api = useApi();
  const alive = useAlive();
  const [feed, setFeed] = useState<Feed | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [token, setToken] = useState("");
  const [code, setCode] = useState<BankCode | null>(null);
  const [topic, setTopic] = useState<string | null>(null); // открытое поле ссылки на тему
  const [confirmOff, setConfirmOff] = useState(false);
  const [pick, setPick] = useState<string[] | null>(null); // несохраненные галочки счетов
  const [checked, setChecked] = useState<Feed["checked"] | null>(null);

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
      setPick(null);
      toast("Токен банка сохранен");
    });
  };

  const toTopic = (link: string) => void act(async () => {
    const f = await api.setBankTopic(link);
    if (!alive.current) return;
    setFeed(f);
    setTopic(null);
    toast(f.topic === null ? "Бот пишет в общий чат группы" : "Тема сохранена");
  });

  const problem = feed ? bankProblem(feed) : null;
  const saved = (feed?.accounts ?? []).filter((a) => a.picked).map((a) => a.key);
  const picked = pick ?? saved;
  const pickChanged = picked.length !== saved.length || picked.some((k) => !saved.includes(k));
  const on = feed?.configured === true && feed.linked;
  const showForm = feed !== null && (!feed.configured || editing);
  return (
    <section className="card stack" aria-labelledby="bi-h">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="bi-h">Приходы на счет</h2>
        {feed && <Badge tone={problem ? "crit" : on ? "ok" : undefined}>{problem ? "Есть ошибка" : on ? "Включены" : "Не подключены"}</Badge>}
      </div>
      <p className="small muted">Когда на счет компании в Т-Банке приходят деньги, бот пишет в личный чат, группу или тему группы: куда, выбираете вы. Переводы между своими счетами не считаются. Приходы и расходы по выбранным счетам сами попадают в <Link to="/admin/finance/transactions">«Финансы»</Link>: их видит и сотрудник, которому открыт этот раздел.</p>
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
            <legend className="small muted">Какие счета вести</legend>
            {feed.accounts.map((a) => (
              <label className="check-row" key={a.key}>
                <input type="checkbox" checked={picked.includes(a.key)} disabled={busy}
                  onChange={(e) => setPick(e.target.checked ? [...picked, a.key] : picked.filter((k) => k !== a.key))} />
                <span>
                  {a.name}{a.last4 && `, …${a.last4}`}
                  {a.picked && a.error && ` (${accountProblem(a)})`}
                </span>
              </label>
            ))}
          </fieldset>
          {pickChanged && (
            <div className="stack">
              <p className="small muted">Счета без галочки не читаем: о приходах на них бот не пишет, их операции уйдут из «Финансов» за несколько минут. Поставите галочку снова, операции вернутся вместе с вашей разметкой.</p>
              <div className="row">
                <button type="button" className="btn admin sm" disabled={busy || picked.length === 0} onClick={() => void act(async () => {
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
          {checked && (
            <Banner kind={checked.shape ? "warn" : "info"}>
              Проверка чтения: приходов за последние 7 дней {checked.incomes}. Сверьте с Т-Бизнесом, свои переводы не считаются.
              {checked.shape && ` ${checked.unclear ? `Операций, которые не смогли разобрать: ${checked.unclear}.` : "Выписку по одному из счетов не смогли разобрать."} Пришлите разработчику снимок этой строки, сумм и номеров в ней нет: ${checked.shape}`}
            </Banner>
          )}
          {feed.linked && (
            <p className="small">{!feed.group ? "Бот пишет в личный чат." : feed.topic === null ? "Бот пишет в общий чат группы." : `Бот пишет в тему № ${feed.topic} группы.`}</p>
          )}
          {feed.linked && feed.group && topic !== null && (
            <form className="stack" aria-label="Тема группы" onSubmit={(e) => { e.preventDefault(); toTopic(topic.trim()); }}>
              <div className="field">
                <label htmlFor="bi-topic">Ссылка на тему</label>
                <input id="bi-topic" className="input" type="text" inputMode="url" autoComplete="off" spellCheck={false} maxLength={300}
                  placeholder="https://t.me/c/1234567890/77" value={topic} disabled={busy} onChange={(e) => setTopic(e.target.value)} aria-describedby="bi-topic-h" />
                <span id="bi-topic-h" className="hint">В Telegram откройте меню темы, «Копировать ссылку». Бот напишет в тему сообщение для проверки. Команда /stop от любого участника группы отключит приходы.</span>
              </div>
              <div className="row">
                <button type="submit" className="btn admin sm" disabled={busy || !topic.trim()}>Сохранить тему</button>
                {feed.topic !== null && <button type="button" className="btn sm" disabled={busy} onClick={() => toTopic("")}>Писать в общий чат</button>}
                <button type="button" className="btn ghost sm" disabled={busy} onClick={() => { setTopic(null); setNotice(null); }}>Отмена</button>
              </div>
            </form>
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
            <span>Писать, кто заплатил и за что. Имя и назначение платежа уйдут в Telegram, это зарубежный сервис.{feed.group && feed.linked && " Их увидят все участники группы."}</span>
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
                Т-Бизнес, «Интеграции», T-API, «Выпустить токен». Отметьте только просмотр счетов и выписки, платежи не разрешайте.
                {feed.server_ip && <> Банк спросит IP-адрес: впишите адрес сервера Echo AI <b>{feed.server_ip}</b>, а не свой.</>} Токен никому не пересылайте: вставьте только сюда.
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
            setTopic(null);
          })}>{feed.linked ? "Подключить другой чат" : "Подключить чат"}</button>
          {feed.linked && feed.group && topic === null && (
            <button className="btn sm" disabled={busy || !botReady} onClick={() => { setTopic(""); setNotice(null); }}>{feed.topic === null ? "Указать тему" : "Сменить тему"}</button>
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
