import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import type { TeamAlertChat, TeamAlertCode } from "../api/types";
import { ConfirmOff } from "../ui/ConfirmOff";
import { Badge, Banner, toast } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
import { fmtDateTime } from "./aiKeysModel";
import { isReauth, notifyBotErrorText } from "./notifyBotModel";
import TopicForm from "./TopicForm";

const POLL_MS = 3000;
const CODE_TTL_MS = 30 * 60_000; // срок кода на сервере (notify.team.CODE_TTL)
/** Куда приходят, винительный падеж: «Приходят в личный чат». Тема ссылкой: нажатие открывает ее в Telegram. */
function Place({ s }: { s: TeamAlertChat }) {
  if (s.chat_type === "private") return <b>личный чат</b>;
  const group = s.chat_title ? `группы «${s.chat_title}»` : "группы";
  if (s.topic === null) return <b>общий чат {group}</b>;
  const name = s.topic_name ? `«${s.topic_name}»` : `№ ${s.topic}`;
  return <>тему {s.topic_url ? <a href={s.topic_url} target="_blank" rel="noreferrer noopener"><b>{name}</b></a> : <b>{name}</b>} {group}</>;
}
const connectLabel = (linked: boolean) => (linked ? "Подключить другой чат" : "Подключить оповещения");

/**
 * Оповещения команды (решение 1228): куда бот пишет нам о сбоях публикации и входах админов. Чат находится сам: суперадмин
 * нажимает «Подключить оповещения», выбирает личный чат или группу и подтверждает в Telegram. Искать id чата не нужно.
 * Ссылка с одноразовым кодом существует только как адрес кнопки: текстом код не показывается.
 */
export default function TeamAlert({ canEdit, onReauth }: { canEdit: boolean; onReauth: () => void }) {
  const api = useApi();
  const [state, setState] = useState<TeamAlertChat | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [code, setCode] = useState<TeamAlertCode | null>(null);
  const [busy, setBusy] = useState<null | "code" | "test" | "topic" | "unlink">(null);
  const [topic, setTopic] = useState(false); // открыто поле ссылки на тему
  const [notice, setNotice] = useState<string | null>(null);
  const [confirmUnlink, setConfirmUnlink] = useState(false);
  const alive = useAlive();
  const linkedNow = useRef(false); // для текстов из таймера: он живет дольше одного рендера

  const load = useCallback(async (quiet = false) => {
    try {
      const s = await api.getTeamAlertChat();
      if (!alive.current) return null;
      linkedNow.current = s.linked;
      setState(s);
      setLoadError(null);
      return s;
    } catch (e) {
      if (alive.current && !quiet) setLoadError(notifyBotErrorText(e));
      return null;
    }
  }, [api]);
  useEffect(() => {
    void load();
  }, [load]);

  // Пока ждем, что человек нажмет Start, раз в 3 секунды спрашиваем сервер; чат нашелся или код истек: перестаем.
  useEffect(() => {
    if (!code) return;
    const expires = Date.parse(code.expires_at);
    const issued = expires - CODE_TTL_MS;
    const timer = window.setInterval(() => {
      void load().then((s) => {
        if (!alive.current) return;
        // привязка считается новой, только если она сделана после выдачи этого кода: старый чат не должен
        // выдать истекший код за успех
        if (s?.linked && !s.code_pending && s.linked_at !== null && Date.parse(s.linked_at) >= issued - 2000) {
          setCode(null);
          toast("Чат для оповещений подключен");
        } else if (Date.now() > expires) {
          setCode(null);
          setNotice(`Время кода вышло. Нажмите «${connectLabel(linkedNow.current)}» еще раз.`);
        }
      });
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [code, load]);

  const fail = (e: unknown) => {
    if (isReauth(e)) onReauth();
    else setNotice(notifyBotErrorText(e));
  };

  async function connect() {
    setBusy("code");
    setNotice(null);
    setConfirmUnlink(false);
    setTopic(false);
    try {
      const c = await api.issueTeamAlertCode();
      if (alive.current) setCode(c);
    } catch (e) {
      if (alive.current) fail(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  }
  async function test() {
    setBusy("test");
    setNotice(null);
    try {
      const r = await api.testTeamAlertChat();
      if (!alive.current) return;
      // сервер узнал названия группы и темы; сбой чтения не показываем: «повторите» заставило бы отправить второй раз
      await load(true);
      if (!alive.current) return;
      if (r.sent && r.topic_lost) setNotice("Темы нет или она закрыта: сообщение ушло в общий чат группы. Откройте тему в Telegram или укажите другую.");
      else if (r.sent) toast("Проверочное сообщение отправлено: посмотрите в Telegram");
      else setNotice(`Telegram не принял сообщение. Проверьте бота выше; если с ботом все в порядке, подключите чат заново: «${connectLabel(true)}» и Start.`);
    } catch (e) {
      if (alive.current) fail(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  }
  async function saveTopic(link: string) {
    setBusy("topic");
    setNotice(null);
    try {
      const s = await api.setTeamAlertTopic(link);
      if (!alive.current) return;
      setState(s);
      setTopic(false);
      toast(s.topic === null ? "Бот пишет в общий чат группы" : "Тема сохранена");
    } catch (e) {
      if (alive.current) fail(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  }
  async function unlink() {
    setBusy("unlink");
    setNotice(null);
    try {
      await api.unlinkTeamAlertChat();
      if (!alive.current) return;
      setCode(null);
      setConfirmUnlink(false);
      await load();
      toast("Чат отключен");
    } catch (e) {
      if (alive.current) {
        setConfirmUnlink(false);
        fail(e);
      }
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  const linked = state?.linked === true;
  const inGroup = linked && state.chat_type !== "private";
  return (
    <section className="card stack" aria-labelledby="ta-h">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="ta-h">Оповещения команды</h2>
        {state && <Badge tone={linked ? "ok" : "warn"}>{linked ? "Подключены" : "Не подключены"}</Badge>}
      </div>
      <p className="small muted">Раз в день список клиентов, которым пора напомнить. Сразу: сбои публикаций и сбора данных, заявки на удаление, входы админов. Клиенты этого не видят.</p>
      {loadError && <Banner kind="warn">{loadError}</Banner>}
      {notice && <Banner kind="crit">{notice}</Banner>}
      {state && linked && (
        <p className="small" style={{ overflowWrap: "anywhere" }}>
          Приходят в <Place s={state} />. {state.chat_type === "private" ? "Чат подключен" : "Группа подключена"} {fmtDateTime(state.linked_at)}.
          {inGroup && state.topic !== null && !state.topic_name && canEdit && " Название темы появится после «Отправить проверку»."}
        </p>
      )}
      {canEdit && inGroup && topic && !code && !confirmUnlink && (
        <TopicForm topic={state.topic} busy={busy !== null} note="Если тему закроют или удалят, оповещения пойдут в общий чат группы."
          onSave={(link) => void saveTopic(link)} onCancel={() => { setTopic(false); setNotice(null); }} />
      )}
      {state && !linked && (
        <p className="small">
          {state.env_fallback
            ? "Сейчас оповещения идут в чат, который вручную задан на сервере. Подключите чат здесь, и он заменит его."
            : "Пока оповещения попадают только в журнал сервера, в Telegram они не приходят."}
        </p>
      )}
      {code && (
        <Banner kind="info">
          <b>Куда присылать?</b>
          <span className="row" style={{ marginTop: 10 }}>
            <a className="btn sm" href={code.link} target="_blank" rel="noreferrer noopener">В личные сообщения</a>
            <a className="btn sm" href={code.group_link} target="_blank" rel="noreferrer noopener">В группу</a>
            <button className="btn ghost sm" type="button" onClick={() => setCode(null)}>Отмена</button>
          </span>
          <span className="small" style={{ display: "block", marginTop: 10 }}>
            В Telegram нажмите Start или выберите группу и вернитесь сюда: чат появится сам. Тему группы укажете здесь же.
          </span>
        </Banner>
      )}
      {canEdit && confirmUnlink && (
        <ConfirmOff busy={busy !== null} working={busy === "unlink"} onYes={() => void unlink()} onNo={() => setConfirmUnlink(false)}>
          <b>Отключить оповещения?</b>{" "}
          {state?.env_fallback
            ? "Оповещения пойдут в чат, который вручную задан на сервере."
            : "Оповещения будут попадать только в журнал сервера, в Telegram они приходить перестанут."}{" "}
          Подключить снова можно в любой момент.
        </ConfirmOff>
      )}
      {canEdit && !confirmUnlink && !code && (
        <div className="row">
          <button className={linked ? "btn sm" : "btn admin sm"} onClick={() => void connect()} disabled={busy !== null}>
            {busy === "code" ? "Готовим ссылку…" : connectLabel(linked)}
          </button>
          {inGroup && !topic && (
            <button className="btn sm" onClick={() => { setTopic(true); setNotice(null); }} disabled={busy !== null}>{state.topic === null ? "Указать тему" : "Сменить тему"}</button>
          )}
          {linked && (
            <button className="btn sm" onClick={() => void test()} disabled={busy !== null}>
              {busy === "test" ? "Отправляем…" : "Отправить проверку"}
            </button>
          )}
          {linked && (
            <button className="btn sm danger" onClick={() => setConfirmUnlink(true)} disabled={busy !== null}>
              Отключить
            </button>
          )}
        </div>
      )}
      {!canEdit && <Banner kind="info">Подключить чат может только суперадмин.</Banner>}
    </section>
  );
}
