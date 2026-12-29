import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import type { MailNotify, NotifyChat, NotifyChatPatch, NotifyCode, NotifyFrequency, NotifyKind, NotifyOverview, NotifyPurpose } from "../api/types";
import { isOwner, isSeat } from "../roles";
import { useMe } from "../auth/session";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, toast } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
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
} from "./notifyModel";
import { Group, Row } from "./SettingRows";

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
  const alive = useAlive();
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
  // раскрыта сразу строка, в которой нужно действие; после сохранения она не схлопывается под рукой
  const [open] = useState(dead || firstConsent || chat.kinds.length === 0);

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
    <Row id={`chat-${chat.id}`} title={chatTitle(chat)} value={<Badge tone={st.tone}>{st.label}</Badge>} open={open}>
    <article className="stack settings-notify-chat" aria-label={chatTitle(chat)}>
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
            <legend className="access-label">Как часто <span className="faint">({FREQUENCY_NOTE})</span></legend>
            <div className="settings-frequency" role="radiogroup" aria-label="Как часто присылать">
              {frequencies.map((f) => (
                <label key={f} className="check-row">
                  <input type="radio" name={`freq-${chat.id}`} checked={freq === f} onChange={() => setFreq(f)} />
                  <span>{FREQUENCY_LABEL[f]}</span>
                </label>
              ))}
            </div>
          </fieldset>
          <fieldset className="field-group" style={{ border: 0, padding: 0, margin: 0 }}>
            <legend className="access-label">Что присылать</legend>
            <div className="settings-kinds">
              {kinds.filter(({ kind, available }) => available || picked.includes(kind)).map(({ kind, available }) => (
                <label key={kind} className="check-row">
                  <input type="checkbox" checked={picked.includes(kind)} disabled={!available} onChange={() => toggle(kind)} />
                  <span>
                    {KIND_LABEL[kind]}
                    {KIND_HINT[kind] && <span className="hint" style={{ display: "block" }}>{KIND_HINT[kind]}</span>}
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
          <b>Отвязать этот чат?</b> Бот перестанет в него писать, выбор сводок сотрется. Вернуть можно новым кодом.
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
    </Row>
  );
}

/** Привязка нового чата: выбор «куда», одноразовый код и ссылка. Пока код действует, список чатов обновляется сам. */
function LinkCard({
  full,
  initial,
  onLinked,
  reload,
}: {
  full: boolean;
  initial: NotifyPurpose | null;
  onLinked: () => void;
  reload: () => Promise<NotifyChat[]>;
}) {
  const api = useApi();
  const [purpose, setPurpose] = useState<NotifyPurpose | null>(initial);
  const [code, setCode] = useState<NotifyCode | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(() => Date.now());
  const [copied, setCopied] = useState(false);
  const alive = useRef(true);
  const baseline = useRef(new Set<string>());
  const generation = useRef(0);
  const [pollError, setPollError] = useState(false);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      generation.current++;
    };
  }, []);
  const selectPurpose = useCallback((value: NotifyPurpose) => {
    generation.current++;
    setPurpose(value);
    setCode(null);
    setBusy(false);
    setError(null);
    setPollError(false);
    setCopied(false);
  }, []);
  useEffect(() => {
    if (initial) selectPurpose(initial);
  }, [initial, selectPurpose]);

  const expired = code !== null && Date.parse(code.expires_at) <= tick;
  useEffect(() => {
    if (!code || expired) return;
    let cancelled = false;
    let checking = false;
    const seq = generation.current;
    const current = () => !cancelled && seq === generation.current && Date.now() < Date.parse(code.expires_at);
    const clock = setInterval(() => setTick(Date.now()), 1000);
    const poll = setInterval(() => {
      if (checking || !current()) return;
      checking = true;
      void reload().then((chats) => {
        if (!current()) return;
        setPollError(false);
        // Параллельная привязка получателя другого типа не подтверждает этот код.
        if (chats.some((c) => (c.chat_type === "supergroup" ? "group" : c.chat_type) === code.purpose &&
          !baseline.current.has(c.id))) {
          generation.current++;
          setCode(null);
          onLinked();
        }
      }, () => {
        if (current()) setPollError(true);
      }).finally(() => { checking = false; });
    }, POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(clock);
      clearInterval(poll);
    };
  }, [code, expired, reload, onLinked]);

  async function issue() {
    if (!purpose || busy) return;
    const seq = ++generation.current;
    setBusy(true);
    setError(null);
    setPollError(false);
    setCopied(false);
    try {
      const chats = await reload();
      if (seq !== generation.current) return;
      baseline.current = new Set(chats.map((c) => c.id));
      const c = await api.notifyNewCode(purpose);
      if (seq !== generation.current) return;
      if (c.purpose !== purpose || !(Date.parse(c.expires_at) > Date.now())) throw new ApiRequestError("bad_response", 502);
      setTick(Date.now());
      setCode(c);
    } catch (e) {
      if (seq === generation.current) setError(notifyErrorText(e));
    } finally {
      if (seq === generation.current) setBusy(false);
    }
  }
  async function copy(text: string) {
    const seq = generation.current;
    try {
      await navigator.clipboard.writeText(text);
      if (alive.current && seq === generation.current) setCopied(true);
    } catch {
      if (alive.current && seq === generation.current) setError("Не удалось скопировать: выделите код и скопируйте вручную.");
    }
  }

  return (
    <div className="stack">
      {full && !initial ? (
        <p className="small muted">Привязано максимальное число чатов. Отвяжите ненужный, чтобы привязать новый.</p>
      ) : (
        <>
          <div className="stack" role="radiogroup" aria-label="Куда присылать">
            {(["private", "group", "channel"] as NotifyPurpose[]).map((p) => (
              <label key={p} className="check-row">
                <input type="radio" name="purpose" checked={purpose === p} onChange={() => selectPurpose(p)} />
                <span>
                  {PURPOSE_LABEL[p]}
                  {PURPOSE_HINT[p] && <span className="hint" style={{ display: "block" }}>{PURPOSE_HINT[p]}</span>}
                </span>
              </label>
            ))}
          </div>
          {error && <Banner kind="crit">{error}</Banner>}
          {pollError && code && !expired && <Banner kind="warn">Не удалось проверить привязку. Повторим автоматически, пока код действует.</Banner>}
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
                Код действует еще {leftText(code.expires_at, tick)}. Чат появится здесь сам.
              </p>
            </div>
          )}
          {expired && <Banner kind="warn">Код истек. Получите новый.</Banner>}
        </>
      )}
    </div>
  );
}

export default function Notify() {
  const me = useMe();
  if (isSeat(me))
    return (
      <div className="set">
        <PageHead title="Уведомления" />
        <MailRow seat />
      </div>
    );
  return <ProjectNotify key={JSON.stringify([me.user.id, me.client.id, isOwner(me)])} owner={isOwner(me)} />;
}

function ProjectNotify({ owner }: { owner: boolean }) {
  const api = useApi();
  const [load, setLoad] = useState<Load>({ status: "loading" });
  const [data, setData] = useState<NotifyOverview | null>(null);
  const [relink, setRelink] = useState<NotifyPurpose | null>(null);
  const alive = useAlive();

  const latest = useRef(0);
  const fetchData = useCallback(async (): Promise<NotifyChat[]> => {
    const seq = ++latest.current;
    try {
      const d = await api.notifyOverview();
      if (alive.current && seq === latest.current) setData(d);
      return d.chats.filter((c) => c.status === "active" && !c.needs_relink);
    } catch (error) {
      if (alive.current && seq === latest.current && error instanceof ApiRequestError &&
        (error.status === 401 || error.status === 403 || error.code === "account_changed")) {
        setData(null);
        setLoad({ status: "error", error });
      }
      throw error;
    }
  }, [api]);
  const linked = useCallback(() => {
    setRelink(null);
    toast("Новый чат в списке. Проверьте получателя и выберите, что присылать");
  }, []);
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

  const head = <PageHead title="Уведомления" />;
  if (!owner)
    return (
      <>
        {head}
        <EmptyState title="Настраивает владелец">Попросите владельца проекта открыть этот раздел.</EmptyState>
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

  const linkedCount = data.chats.filter((c) => !c.needs_relink).length;
  const none = data.chats.length === 0;

  return (
    <div className="set">
      {head}
      {!botReady && <Banner kind="warn">Telegram-бот сейчас не подключен: сводки не отправляются{none ? ", привязать чат пока нельзя" : ", новый чат привязать нельзя"}.</Banner>}
      {(!none || botReady) && (
        <Group title="Сводки в Telegram">
          {data.chats.map((c) => (
            <ChatCard key={c.id} chat={c} frequencies={data.frequencies} kinds={data.kinds} onChange={replace} onUnlinked={drop} onRelink={
                botReady
                  ? (p) => {
                      setRelink(p);
                      requestAnimationFrame(() => {
                        const link = document.querySelector<HTMLDetailsElement>('[data-setting="notify-link"]');
                        if (!link) return;
                        link.open = true; // человек мог свернуть строку после первого нажатия
                        link.scrollIntoView?.({ behavior: "smooth", block: "center" });
                      });
                    }
                  : undefined
              }
            />
          ))}
          {botReady && (
            <Row id="notify-link" title={none ? "Подключить Telegram" : "Добавить чат"} value={none ? null : `${linkedCount} из ${data.max_chats}`} open={none || relink !== null}>
              <LinkCard full={linkedCount >= data.max_chats} initial={relink} onLinked={linked} reload={fetchData} />
            </Row>
          )}
        </Group>
      )}
      <MailRow />
    </div>
  );
}

/** Письма о том, что по проекту нужно действие (Issue #626), и о готовом отчете: у них отдельное согласие (Issue #1461),
 * его отметка видна, пока сервер шлет такие письма или она уже стоит. Нет отправки на сервере: блока нет, но включивший письма
 * видит отметку и может их отключить. */
function MailRow({ seat = false }: { seat?: boolean }) {
  const api = useApi();
  const [state, setState] = useState<MailNotify | "error" | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let alive = true;
    api.getMailNotify().then(
      (d) => alive && setState(d),
      () => alive && setState("error"),
    );
    return () => {
      alive = false;
    };
  }, [api]);
  if (state === null || (state !== "error" && !state.available && !state.on && !state.reports_on)) return null;

  async function change(input: { on: boolean } | { reports_on: boolean }) {
    setBusy(true);
    setFailed(false);
    try {
      setState(await api.setMailNotify(input));
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Group title="Письма на почту">
      <div className="card stack">
        {state === "error" ? (
          <p className="small">Настройка писем не загрузилась. Обновите страницу.</p>
        ) : !state.address ? (
          <p className="small">
            Чтобы получать письма, <Link to="/settings#login-methods">привяжите почту</Link>.
          </p>
        ) : (
          <>
            <label className="check-row">
              <input type="checkbox" checked={state.on} disabled={busy} onChange={(e) => void change({ on: e.target.checked })} />
              <span>Присылать на {state.address}, когда нужно ваше действие</span>
            </label>
            <p className="small muted">{seat ? "Статья ждет согласования." : "Статья ждет согласования или подключение перестало работать."}</p>
            {(state.reports || state.reports_on) && (
              <>
                <label className="check-row">
                  <input type="checkbox" checked={state.reports_on === true} disabled={busy} onChange={(e) => void change({ reports_on: e.target.checked })} />
                  <span>Присылать на {state.address}, когда готов отчет за неделю или месяц</span>
                </label>
                <p className="small muted">{state.reports ? `Недельный отчет, который ушел в ${seat ? "группу Telegram" : "Telegram"} этого проекта, письмом не повторяем.` : "Сейчас такие письма не отправляются."}</p>
              </>
            )}
            <p className="small muted">Не чаще письма в день.</p>
          </>
        )}
        {failed && <p className="error-text" role="alert">Не сохранилось. Попробуйте еще раз.</p>}
      </div>
    </Group>
  );
}
