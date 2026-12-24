import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ACCESS_INVITE_PATH } from "../accessLink";
import { useApi } from "../api/context";
import type { GoogleSiteAdd } from "../api/types";
import { useMe, useSession } from "../auth/session";
import { CONNECTIONS_PATH } from "../connectReturn";
import { google } from "../google";
import { addErrorText, addTask, addText, pluginNeed } from "../googleSite";
import { isOwner } from "../roles";
import { codeSteps } from "../siteSetup";
import { Badge, Banner, fmtDate, toast } from "../ui/kit";
import { GoogleConnectNote, useGoogleConnect } from "./GoogleAccess";
import { CopyButton } from "./ProviderGuide";

const BUSY_MS = 4000;
const WAIT_MS = 15000;
const ASKED_MS = 180_000; // дольше кнопку не держим
const SLOW = "Проверка затянулась. Итог появится здесь сам.";

/**
 * «Сайт в Google» (Issue #357): сервер сам добавляет сайт в Search Console, здесь ход и то, что нужно от человека. Карточки
 * нет, пока сервер этого не умеет, Google не подключен или сайт уже выбран. inside: внутри шага Google, без своей рамки.
 * onState: ход для соседних строк экрана, null, когда карточки нет.
 */
export function GoogleSiteCard({ inside = false, quiet = false, onShown, onDone, onState }: { inside?: boolean; quiet?: boolean; onShown?: (shown: boolean) => void; onDone?: () => void; onState?: (data: GoogleSiteAdd | null) => void }) {
  const me = useMe();
  const g = google(me);
  const on = me.google_site_add === true && me.site !== null && !me.site.gsc_site_url && (g?.status === "connected" || g?.status === "action_required");
  // Другой сайт или другой доступ: карточка начинает с чистого листа.
  const key = `${me.client.id}|${me.site?.url}|${g?.version ?? g?.updated_at}`;
  useEffect(() => {
    if (!on) onShown?.(false);
  }, [on, onShown]);
  return on ? <Card key={key} inside={inside} quiet={quiet} onShown={onShown} onDone={onDone} onState={onState} /> : null;
}

function Card({ inside, quiet, onShown, onDone, onState }: { inside: boolean; quiet: boolean; onShown?: (shown: boolean) => void; onDone?: () => void; onState?: (data: GoogleSiteAdd | null) => void }) {
  const api = useApi();
  const me = useMe();
  const { refreshQuiet } = useSession();
  const owner = isOwner(me);
  const blue = quiet ? "btn" : "btn primary"; // quiet: главная кнопка экрана стоит в другом месте
  const connect = useGoogleConnect(CONNECTIONS_PATH);
  const [data, setData] = useState<GoogleSiteAdd | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [asked, setAsked] = useState<{ was: string | null; code: boolean } | null>(null); // нажали «проверить» и ждем итога; was: прежняя проверка, code: на экране был код
  const [checked, setChecked] = useState<{ at: string | null; code: boolean } | null>(null); // проверка, которую запустило нажатие
  const [slow, setSlow] = useState(false);
  const alive = useRef(true);
  const acts = useRef(0); // ответ чтения, начатого до нажатия, старше ответа на нажатие
  const done = useRef(onDone);
  done.current = onDone;

  const accept = useCallback(
    (fresh: GoogleSiteAdd) => {
      if (!alive.current) return;
      setFailed(false);
      setData(fresh);
      if (fresh.status !== "done") return;
      // Сайт добавлен и выбран: остальные карточки берут его из /api/me.
      toast("Сайт добавлен в Google");
      void refreshQuiet();
      done.current?.();
    },
    [refreshQuiet],
  );
  const load = useCallback(async () => {
    const mine = acts.current;
    try {
      const fresh = await api.getGoogleSiteAdd();
      if (mine === acts.current) accept(fresh);
    } catch {
      if (alive.current && mine === acts.current) setFailed(true);
    }
  }, [api, accept]);
  useEffect(() => {
    alive.current = true;
    void load();
    return () => {
      alive.current = false;
    };
  }, [load]);

  const visible = data !== null && data.status !== "done" && (data.status !== "off" || data.need !== null || data.can_start);
  // До первого ответа молчим: иначе шаги «сделайте в Google» мелькнут и пропадут.
  const known = data !== null || failed;
  useEffect(() => {
    if (known) onShown?.(visible);
  }, [known, visible, onShown]);
  useEffect(() => {
    onState?.(data);
  }, [data, onState]);
  useEffect(() => () => onState?.(null), [onState]);
  // Нажатие без единого слова не отличить от сбоя (№1206, замечание 53): ждем новую проверку и называем итог.
  useEffect(() => {
    if (!asked || !data || (data.status === "active" && (data.busy || data.checked_at === asked.was))) return;
    setAsked(null);
    setSlow(false);
    setChecked({ at: data.checked_at, code: asked.code });
  }, [asked, data]);
  useEffect(() => {
    if (!asked) return;
    const timer = setTimeout(() => setSlow(true), ASKED_MS);
    return () => clearTimeout(timer);
  }, [asked]);
  const pause = data?.status === "active" ? (data.busy || (asked && !slow) ? BUSY_MS : WAIT_MS) : failed ? WAIT_MS : null;
  useEffect(() => {
    if (pause === null) return;
    const timer = setInterval(() => document.visibilityState !== "hidden" && void load(), pause);
    return () => clearInterval(timer);
  }, [pause, load]);

  async function act(fn: () => Promise<GoogleSiteAdd>, check = false) {
    setBusy(true);
    setError(null);
    setAsked(null);
    setChecked(null);
    setSlow(false);
    acts.current += 1;
    try {
      const fresh = await fn();
      accept(fresh);
      if (check && alive.current) setAsked({ was: fresh.checked_at, code: data?.tag != null });
    } catch (e) {
      if (alive.current) setError(addErrorText(e));
      void load();
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  if (!visible || !data) return null;
  const say = addText(data);
  const checking = data.busy || (asked !== null && !slow);
  const lock = busy || checking;
  const starts = data.status === "expired" || data.can_start;
  const manual = data.tag !== null;
  return (
    <section className={inside ? "stack" : "card stack"} aria-labelledby="gs-title" data-google-site={data.need ?? data.status}>
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="gs-title" style={{ fontSize: 18 }}>Сайт в Google</h2>
        <Badge tone={say.you ? "warn" : undefined}>{say.you ? "Нужны вы" : "Работаем сами"}</Badge>
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      {connect.error && <Banner kind="crit">{connect.error}</Banner>}
      <p style={{ margin: 0 }}>
        <b>{say.title}.</b> {say.text}
      </p>
      {manual && data.tag && (
        <>
          <div className="dns-val">
            <span className="mono small">{data.tag}</span>
            <CopyButton value={data.tag} what="код Google" />
          </div>
          <details className="small">
            <summary>Как вставить код</summary>
            <ol style={{ margin: "8px 0 0", paddingLeft: 18 }}>
              {codeSteps(data.channel).map((s) => (
                <li key={s}>{s}</li>
              ))}
            </ol>
          </details>
          <div className="row small">
            <span>Сайт ведет другой человек? Отправьте ему задание с кодом.</span>
            <CopyButton value={addTask(data)} what="задание с кодом" />
          </div>
        </>
      )}
      {data.need === "grant" && !data.by_link && owner && <GoogleConnectNote />}
      {owner && (
        <div className="row">
          {data.need === "check_account" && (
            <button type="button" className={blue} disabled={lock} onClick={() => void act(() => api.confirmGoogleAccount(data.version))}>
              Да, это аккаунт клиента
            </button>
          )}
          {(data.need === "grant" || data.need === "reconnect") && !data.by_link && me.google_available && (
            <button type="button" className={blue} disabled={connect.busy} onClick={() => void connect.start(true)}>
              {connect.busy ? "Переходим в Google…" : "Подключить Google заново"}
            </button>
          )}
          {data.need === "grant" && data.by_link && (
            <Link className="btn" to="/settings">
              Открыть «Настройки»
            </Link>
          )}
          {data.need === "reconnect" && data.by_link && (
            <Link className={blue} to={ACCESS_INVITE_PATH}>
              Запросить доступ
            </Link>
          )}
          {pluginNeed(data.need) && (
            <a className="btn" href={api.sitePluginUrl()}>
              Скачать плагин
            </a>
          )}
          {data.need === "reconnect_wordpress" && (
            <Link className="btn" to="/connect?step=access">
              Подключить WordPress
            </Link>
          )}
          {starts && (
            <button type="button" className={blue} disabled={lock} onClick={() => void act(() => api.checkGoogleSiteAdd())}>
              {data.status === "expired" ? "Продолжить" : "Добавить"}
            </button>
          )}
          {data.status === "active" && data.need !== "check_account" && data.need !== "reconnect" && data.need !== "grant" && (
            <button type="button" className={manual ? blue : "btn"} disabled={lock} onClick={() => void act(() => api.checkGoogleSiteAdd(), true)}>
              {checking ? "Проверяем…" : manual ? "Код вставлен, проверить" : "Проверить сейчас"}
            </button>
          )}
        </div>
      )}
      {data.status === "active" && ((checked !== null && checked.at === data.checked_at) || slow) && (
        <p className="small" role="status" style={{ margin: 0 }} data-google-checked>
          {slow ? SLOW : manual && checked?.code ? "Проверили только что: Google пока не подтвердил сайт. Проверьте, что код стоит на главной странице, и нажмите снова." : "Проверили только что."}
        </p>
      )}
      {!owner && say.you && <p className="small muted">Это делает владелец проекта.</p>}
      {data.status === "active" && data.checked_at && <p className="small muted" style={{ margin: 0 }}>Последняя проверка {fmtDate(data.checked_at)}. Дальше проверяем сами.</p>}
    </section>
  );
}
