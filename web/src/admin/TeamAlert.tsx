import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import type { TeamAlertChat, TeamAlertCode } from "../api/types";
import { Badge, Banner, toast } from "../ui/kit";
import { fmtDateTime } from "./aiKeys";
import { isReauth, notifyBotErrorText } from "./notifyBot";

const POLL_MS = 3000;
const CODE_TTL_MS = 30 * 60_000; // срок кода на сервере (notify.team.CODE_TTL)
const CHAT_LABEL: Record<string, string> = { private: "личный чат", group: "группа", supergroup: "группа" };
const connectLabel = (linked: boolean) => (linked ? "Подключить другой чат" : "Подключить оповещения");

/**
 * Оповещения команды (решение 1228): куда бот пишет нам о сбоях публикации и входах админов. Чат находится сам: суперадмин
 * нажимает «Подключить оповещения», открывает ссылку в Telegram и нажимает Start. Искать id чата не нужно.
 * Ссылка с одноразовым кодом существует только как адрес кнопки: текстом код не показывается.
 */
export default function TeamAlert({ canEdit, onReauth }: { canEdit: boolean; onReauth: () => void }) {
  const api = useApi();
  const [state, setState] = useState<TeamAlertChat | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [code, setCode] = useState<TeamAlertCode | null>(null);
  const [busy, setBusy] = useState<null | "code" | "test" | "unlink">(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirmUnlink, setConfirmUnlink] = useState(false);
  const alive = useRef(true);
  const linkedNow = useRef(false); // для текстов из таймера: он живет дольше одного рендера
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const load = useCallback(async () => {
    try {
      const s = await api.getTeamAlertChat();
      if (!alive.current) return null;
      linkedNow.current = s.linked;
      setState(s);
      setLoadError(null);
      return s;
    } catch (e) {
      if (alive.current) setLoadError(notifyBotErrorText(e));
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
      if (r.sent) toast("Проверочное сообщение отправлено: посмотрите в Telegram");
      else setNotice(`Telegram не принял сообщение. Проверьте бота выше; если с ботом все в порядке, подключите чат заново: «${connectLabel(true)}» и Start.`);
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
  return (
    <section className="card stack" aria-labelledby="ta-h">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="ta-h">Оповещения команды</h2>
        {state && <Badge tone={linked ? "ok" : "warn"}>{linked ? "Подключены" : "Не подключены"}</Badge>}
      </div>
      <p className="small muted">
        Сюда бот пишет нам, не клиентам: сбои публикации и сбора данных, заявки на удаление, входы админов. Номера чата искать не нужно: откройте ссылку и нажмите Start.
      </p>
      {loadError && <Banner kind="warn">{loadError}</Banner>}
      {notice && <Banner kind="crit">{notice}</Banner>}
      {state && linked && (
        <p className="small">
          Подключено: {CHAT_LABEL[state.chat_type ?? ""] ?? "чат"}, {fmtDateTime(state.linked_at)}.
        </p>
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
          <b>Осталось два шага.</b>
          <ol className="small" style={{ margin: "6px 0 0 18px" }}>
            <li>
              Нажмите <a href={code.link} target="_blank" rel="noreferrer noopener">«Открыть Telegram и нажать Start»</a>
              {" "}(оповещения придут вам в личный чат). Для группы нужна{" "}
              <a href={code.group_link} target="_blank" rel="noreferrer noopener">эта ссылка</a>: выберите группу и добавьте бота.
            </li>
            <li>Вернитесь сюда: страница сама увидит чат, обновлять ее не нужно. Ссылка действует до {fmtDateTime(code.expires_at)}.</li>
          </ol>
        </Banner>
      )}
      {canEdit && confirmUnlink && (
        <Banner kind="warn">
          <b>Отключить оповещения?</b>{" "}
          {state?.env_fallback
            ? "Оповещения пойдут в чат, который вручную задан на сервере."
            : "Оповещения будут попадать только в журнал сервера, в Telegram они приходить перестанут."}{" "}
          Подключить снова можно в любой момент.
          <span className="row" style={{ marginTop: 10 }}>
            <button className="btn danger sm" onClick={() => void unlink()} disabled={busy !== null}>
              {busy === "unlink" ? "Отключаем…" : "Да, отключить"}
            </button>
            <button className="btn ghost sm" onClick={() => setConfirmUnlink(false)} disabled={busy !== null}>
              Не отключать
            </button>
          </span>
        </Banner>
      )}
      {canEdit && !confirmUnlink && (
        <div className="row">
          <button className="btn admin sm" onClick={() => void connect()} disabled={busy !== null}>
            {busy === "code" ? "Готовим ссылку…" : connectLabel(linked)}
          </button>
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
