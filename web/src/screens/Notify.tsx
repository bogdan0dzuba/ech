import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import type { NotifyChat, NotifyChatPatch, NotifyCode, NotifyFrequency, NotifyKind, NotifyOverview, NotifyPurpose } from "../api/types";
import { isOwner } from "../roles";
import { useMe } from "../auth/session";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, plural, toast } from "../ui/kit";
import {
  chatState,
  chatTitle,
  CONSENT_TEXT,
  FREQUENCY_LABEL,
  FREQUENCY_NOTE,
  KIND_HINT,
  KIND_LABEL,
  leftText,
  notifyErrorText,
  PURPOSE_HINT,
  PURPOSE_LABEL,
  sameKinds,
} from "./notify";

type Load = { status: "loading" } | { status: "error"; error: unknown } | { status: "ready" };
const POLL_MS = 4000;

const fmtDateTime = (iso: string | null): string => {
  if (!iso) return "нет данных";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "нет данных";
  return `${d.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "Europe/Moscow" })} МСК`;
};

/** Один привязанный чат: выбор частоты и видов сводок, пауза, отвязка. Черновик живет здесь и уходит на сервер только по «Сохранить». */
function ChatCard({
  chat,
  frequencies,
  kinds,
  onChange,
  onUnlinked,
  onRelink,
}: {
  chat: NotifyChat;
  frequencies: NotifyFrequency[];
  kinds: { kind: NotifyKind; available: boolean }[];
  onChange: (c: NotifyChat) => void;
  onUnlinked: (id: string) => void;
  /** Нет функции: бот не подключен, заново привязать нельзя. */
  onRelink?: (purpose: NotifyPurpose) => void;
}) {
  const api = useApi();
  const [freq, setFreq] = useState<NotifyFrequency>(chat.frequency);
  const [picked, setPicked] = useState<NotifyKind[]>(chat.kinds);
  const [busy, setBusy] = useState<null | "save" | "pause" | "unlink">(null);
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  // Сервер ответил новыми настройками (после сохранения или обновления списка): черновик равен сохраненному.
  useEffect(() => {
    setFreq(chat.frequency);
    setPicked(chat.kinds);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chat.frequency, chat.kinds.join(",")]);

  const st = chatState(chat);
  const dirty = freq !== chat.frequency || !sameKinds(picked, chat.kinds);
  const firstConsent = !chat.consent_at;
  const dead = chat.needs_relink;
  const purpose: NotifyPurpose = chat.chat_type === "channel" ? "channel" : chat.chat_type === "private" ? "private" : "group";
  const h = `chat-h-${chat.id}`;

  async function run(kind: "save" | "pause" | "unlink", fn: () => Promise<void>) {
    setBusy(kind);
    setError(null);
    try {
      await fn();
    } catch (e) {
      if (alive.current) setError(notifyErrorText(e));
    } finally {
      if (alive.current) setBusy(null);
    }
  }
  const save = () =>
    run("save", async () => {
      // уходит только измененное: незнакомое серверное значение, которого экран не понял, не перезаписывается
      const patch: NotifyChatPatch = {};
      if (freq !== chat.frequency) patch.frequency = freq;
      if (!sameKinds(picked, chat.kinds)) patch.kinds = picked;
      const next = await api.notifyPatchChat(chat.id, patch);
      if (!alive.current) return;
      onChange(next);
      toast(next.kinds.length ? "Сохранено: сводки пойдут в этот чат" : "Сохранено: бот в этот чат ничего не шлет");
    });
  const pause = () =>
    run("pause", async () => {
      const next = await api.notifyPatchChat(chat.id, { paused: !chat.paused });
      if (alive.current) {
        onChange(next);
        toast(next.paused ? "Сводки на паузе" : "Сводки снова включены");
      }
    });
  const unlink = () =>
    run("unlink", async () => {
      await api.notifyUnlinkChat(chat.id);
      if (alive.current) {
        onUnlinked(chat.id);
        toast("Чат отвязан. Бот в него больше не пишет");
      }
    });

  const toggle = (k: NotifyKind) => setPicked((xs) => (xs.includes(k) ? xs.filter((x) => x !== k) : [...xs, k]));

  return (
    <article className="card stack" aria-labelledby={h}>
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id={h}>{chatTitle(chat)}</h2>
        <Badge tone={st.tone}>{st.label}</Badge>
      </div>
      {st.hint && <p className="small muted">{st.hint}</p>}

      {dead ? (
        <>
          <div className="row">
            {onRelink && (
              <button className="btn primary sm" onClick={() => onRelink(purpose)}>
                Привязать заново
              </button>
            )}
            {!confirm && (
              <button className="btn sm danger" onClick={() => setConfirm(true)}>
                Отвязать
              </button>
            )}
          </div>
        </>
      ) : (
        <>
          <fieldset className="field-group" style={{ border: 0, padding: 0, margin: 0 }}>
            <legend className="access-label">Как часто</legend>
            <div className="stack" role="radiogroup" aria-label="Как часто присылать">
              {frequencies.map((f) => (
                <label key={f} className="check-row">
                  <input type="radio" name={`freq-${chat.id}`} checked={freq === f} onChange={() => setFreq(f)} />
                  <span>{FREQUENCY_LABEL[f]}</span>
                </label>
              ))}
            </div>
            <span className="hint">{FREQUENCY_NOTE}</span>
          </fieldset>
          <fieldset className="field-group" style={{ border: 0, padding: 0, margin: 0 }}>
            <legend className="access-label">Что присылать</legend>
            <div className="stack">
              {kinds.map(({ kind, available }) => (
                <label key={kind} className="check-row">
                  <input type="checkbox" checked={picked.includes(kind)} disabled={!available} onChange={() => toggle(kind)} />
                  <span>
                    {KIND_LABEL[kind]}
                    <span className="hint" style={{ display: "block" }}>
                      {KIND_HINT[kind]}
                    </span>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
          <p className="small muted">{CONSENT_TEXT}</p>
        </>
      )}

      <dl className="kv small">
        <dt>Привязан</dt>
        <dd>{fmtDate(chat.linked_at)}</dd>
        <dt>Последняя сводка</dt>
        <dd>{chat.last_sent_at ? fmtDateTime(chat.last_sent_at) : "еще не было"}</dd>
      </dl>
      {error && <Banner kind="crit">{error}</Banner>}
      {confirm ? (
        <Banner kind="warn">
          <b>Отвязать этот чат?</b> Бот перестанет в него писать, ваш выбор здесь сотрется. Вернуть можно новым кодом.
          <span className="row" style={{ marginTop: 10 }}>
            <button className="btn danger sm" onClick={() => void unlink()} disabled={busy !== null}>
              {busy === "unlink" ? "Отвязываем…" : "Да, отвязать"}
            </button>
            <button className="btn ghost sm" onClick={() => setConfirm(false)} disabled={busy !== null}>
              Не отвязывать
            </button>
          </span>
        </Banner>
      ) : (
        !dead && (
          <div className="row">
            <button className="btn primary" onClick={() => void save()} disabled={!dirty || busy !== null}>
              {busy === "save" ? "Сохраняем…" : firstConsent ? "Сохранить и разрешить" : "Сохранить"}
            </button>
            {!firstConsent && (
              <button className="btn" onClick={() => void pause()} disabled={busy !== null}>
                {busy === "pause" ? "Подождите…" : chat.paused ? "Включить снова" : "Пауза"}
              </button>
            )}
            <button className="btn danger" onClick={() => setConfirm(true)} disabled={busy !== null}>
              Отвязать
            </button>
          </div>
        )
      )}
    </article>
  );
}

/** Привязка нового чата: выбор «куда», одноразовый код и ссылка. Пока код действует, список чатов обновляется сам. */
function LinkCard({
  bot,
  full,
  initial,
  onLinked,
  reload,
}: {
  bot: string;
  full: boolean;
  initial: NotifyPurpose | null;
  onLinked: () => void;
  reload: () => Promise<string[]>;
}) {
  const api = useApi();
  const [purpose, setPurpose] = useState<NotifyPurpose | null>(initial);
  const [code, setCode] = useState<NotifyCode | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(() => Date.now());
  const [copied, setCopied] = useState(false);
  const alive = useRef(true);
  const baseline = useRef<string[]>([]);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  useEffect(() => {
    if (initial) setPurpose(initial);
  }, [initial]);

  const expired = code !== null && Date.parse(code.expires_at) <= tick;
  // Пока код действует: секундомер и опрос списка чатов. Увеличился список: чат привязан, код больше не нужен.
  useEffect(() => {
    if (!code || expired) return;
    const clock = setInterval(() => setTick(Date.now()), 1000);
    const poll = setInterval(() => {
      void reload().then((ids) => {
        // новый рабочий чат (или вернувшийся в работу): отвязка другого чата за это время код не гасит
        if (alive.current && ids.some((id) => !baseline.current.includes(id))) {
          setCode(null);
          onLinked();
        }
      }, () => undefined);
    }, POLL_MS);
    return () => {
      clearInterval(clock);
      clearInterval(poll);
    };
  }, [code, expired, reload, onLinked]);

  async function issue() {
    if (!purpose) return;
    setBusy(true);
    setError(null);
    setCopied(false);
    try {
      baseline.current = await reload();
      const c = await api.notifyNewCode(purpose);
      if (!alive.current) return;
      setTick(Date.now());
      setCode(c);
    } catch (e) {
      if (alive.current) setError(notifyErrorText(e));
    } finally {
      if (alive.current) setBusy(false);
    }
  }
  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
    } catch {
      setError("Не удалось скопировать: выделите код и скопируйте вручную.");
    }
  }

  return (
    <section className="card stack" aria-labelledby="link-h">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="link-h">Привязать чат</h2>
      </div>
      {full && !initial ? (
        <p className="small muted">Привязано максимальное число чатов. Отвяжите ненужный, чтобы привязать новый.</p>
      ) : (
        <>
          <p className="small muted">Выберите получателя и получите код. Подтвердите привязку в Telegram у бота {bot}. После подтверждения чат появится здесь: затем выберите сводки и сохраните настройки. Код действует 30 минут и работает один раз.</p>
          <div className="stack" role="radiogroup" aria-label="Куда присылать">
            {(["private", "group", "channel"] as NotifyPurpose[]).map((p) => (
              <label key={p} className="check-row">
                <input type="radio" name="purpose" checked={purpose === p} onChange={() => { setPurpose(p); setCode(null); setError(null); }} />
                <span>
                  {PURPOSE_LABEL[p]}
                  <span className="hint" style={{ display: "block" }}>
                    {PURPOSE_HINT[p]}
                  </span>
                </span>
              </label>
            ))}
          </div>
          {error && <Banner kind="crit">{error}</Banner>}
          {!code || expired ? (
            <div className="row">
              <button className="btn primary" onClick={() => void issue()} disabled={!purpose || busy}>
                {busy ? "Получаем код…" : expired ? "Получить новый код" : "Получить код"}
              </button>
            </div>
          ) : (
            <div className="stack" aria-live="polite">
              {code.link && (
                <div className="row">
                  <a className="btn primary" href={code.link} target="_blank" rel="noreferrer noopener">
                    Открыть в Telegram
                  </a>
                </div>
              )}
              <p className="small">{code.instruction}</p>
              {(code.purpose === "channel" || !code.link) && (
                <div className="copybox">
                  <span className="mono" data-testid="notify-code">{`/start ${code.code}`}</span>
                  <button className="btn sm" onClick={() => void copy(`/start ${code.code}`)}>
                    {copied ? "Скопировано" : "Копировать"}
                  </button>
                </div>
              )}
              <p className="small muted">
                Осталось {leftText(code.expires_at, tick)}. Код показан один раз. Когда привяжете, чат появится здесь сам.
              </p>
            </div>
          )}
          {expired && <Banner kind="warn">Код истек. Получите новый.</Banner>}
        </>
      )}
    </section>
  );
}

export default function Notify() {
  const me = useMe();
  const api = useApi();
  const owner = isOwner(me);
  const [load, setLoad] = useState<Load>({ status: "loading" });
  const [data, setData] = useState<NotifyOverview | null>(null);
  const [relink, setRelink] = useState<NotifyPurpose | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  /** Обновить список. Возвращает id рабочих чатов: по ним опрос привязки видит новый или вернувшийся в работу чат. */
  const fetchData = useCallback(async (): Promise<string[]> => {
    const d = await api.notifyOverview();
    if (alive.current) setData(d);
    return d.chats.filter((c) => c.status === "active").map((c) => c.id);
  }, [api]);
  const reload = useCallback(() => {
    setLoad({ status: "loading" });
    fetchData().then(
      () => alive.current && setLoad({ status: "ready" }),
      (error) => alive.current && setLoad({ status: "error", error }),
    );
  }, [fetchData]);
  useEffect(() => {
    if (owner) reload();
  }, [owner, reload]);

  const head = <PageHead title="Уведомления" sub="Сводки о статьях и подключениях в Telegram: в личный чат, группу или канал." />;
  if (!owner)
    return (
      <>
        {head}
        <EmptyState title="Настраивает владелец">Уведомления привязывает и настраивает только владелец клиента. Попросите его открыть этот раздел.</EmptyState>
      </>
    );
  if (load.status === "loading")
    return (
      <>
        {head}
        <LoadingBlock rows={3} label="Загружаем уведомления" />
      </>
    );
  if (load.status === "error" || !data)
    return (
      <>
        {head}
        <ErrorState title="Не удалось загрузить уведомления" hint={notifyErrorText(load.status === "error" ? load.error : null)} onRetry={reload} />
      </>
    );

  const replace = (c: NotifyChat) => setData((d) => (d ? { ...d, chats: d.chats.map((x) => (x.id === c.id ? c : x)) } : d));
  const drop = (id: string) => setData((d) => (d ? { ...d, chats: d.chats.filter((x) => x.id !== id) } : d));

  const botReady = data.configured && !!data.bot;

  return (
    <>
      {head}
      {!botReady && <Banner kind="warn">Telegram-бот сейчас не подключен: сводки не отправляются{data.chats.length === 0 ? ", привязать чат пока нельзя" : ", новый чат привязать нельзя"}. Мы сообщим, когда он заработает.</Banner>}
      {data.chats.length === 0 ? (
        <EmptyState title="Чатов пока нет">{botReady ? "Привяжите чат ниже: бот присылает сводки только туда, куда вы его сами подключили." : "Когда бот заработает, здесь можно будет привязать чат."}</EmptyState>
      ) : (
        <>
          <p className="small muted">
            Привязано: {plural(data.chats.length, "чат", "чата", "чатов")} из {data.max_chats}.
          </p>
          <ul className="stack" style={{ listStyle: "none", margin: 0, padding: 0 }} aria-label="Привязанные чаты">
            {data.chats.map((c) => (
              <li key={c.id}>
                <ChatCard chat={c} frequencies={data.frequencies} kinds={data.kinds} onChange={replace} onUnlinked={drop} onRelink={
                    botReady
                      ? (p) => {
                          setRelink(p);
                          document.getElementById("link-h")?.scrollIntoView?.({ behavior: "smooth" });
                        }
                      : undefined
                  }
                />
              </li>
            ))}
          </ul>
        </>
      )}
      {botReady && data.bot && (
      <LinkCard
        bot={data.bot}
        full={data.chats.filter((c) => !c.needs_relink).length >= data.max_chats}
        initial={relink}
        onLinked={() => {
          setRelink(null);
          toast("Чат привязан. Выберите, что присылать");
        }}
        reload={fetchData}
      />
      )}
    </>
  );
}
