import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { beginConnect } from "../auth/login";
import { useMe, useSession } from "../auth/session";
import { firstOpenService, type Loadable, type ServiceId, serviceViews, type ServiceView, setSkipped, STATE_LABEL, summary, useSkipped } from "../connections";
import { errorText } from "../errors";
import { EMAIL_USER_YANDEX_HINT, needsYandexHint, yandex } from "../setup";
import { Badge, Banner, PageHead, toast } from "../ui/kit";
import { CONNECTION_STATUS } from "../ui/status";
import { QuickSite } from "./QuickSite";

/** Ответ сервера для карточки: загружается, не получен или готов. Сбой не прячет остальные карточки. */
function useLoadable<T>(load: () => Promise<T>, enabled: boolean): Loadable<T> & { retry: () => void } {
  const [state, setState] = useState<Loadable<T>>({ status: "loading" });
  const [n, setN] = useState(0);
  const alive = useRef(true);
  const fn = useRef(load);
  fn.current = load;
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  useEffect(() => {
    if (!enabled) return;
    fn.current().then(
      (data) => alive.current && setState({ status: "ready", data }),
      () => alive.current && setState({ status: "failed" }),
    );
  }, [enabled, n]);
  // Повтор после сбоя: снова «загружаем», затем ответ или снова «нет данных».
  return { ...state, retry: () => (setState({ status: "loading" }), setN((x) => x + 1)) } as Loadable<T> & { retry: () => void };
}

/** Куда ведет основная кнопка карточки: сервис открывается напрямую, без прохода по остальным. */
const TARGET: Record<ServiceId, string> = {
  site: "/connect?step=site",
  metrika: "/connect?step=metrika",
  webmaster: "/connect?step=webmaster",
  google: "/connect?step=google",
  access: "/connect?step=access",
  blog: "/settings",
};

function primaryLabel(v: ServiceView): string {
  if (v.id === "blog") return "Открыть настройки блога";
  if (v.id === "site") return v.state === "connected" ? "Изменить" : "Указать сайт";
  switch (v.state) {
    case "connected":
      return "Изменить";
    case "in_progress":
      return "Продолжить";
    case "action_required":
      return "Исправить";
    case "error":
    case "no_data":
    case "loading":
      return "Открыть";
    default:
      return "Подключить";
  }
}

/** Куда вернуть фокус после действия: кнопка карточки по `data-act` или заголовок карточки. */
type FocusReq = { id: ServiceId | "yandex"; act: "skip" | "unskip" | "disconnect" | "confirm" | "heading" };

/**
 * Экран «Подключения» (Issue #437, решение 101): все сервисы на одном экране, подключать можно в любом порядке,
 * любой сервис можно пропустить и вернуться к нему позже. Пошаговый мастер остается помощником по кнопке «Пройти по шагам».
 * Состояние каждой карточки берется из ответов сервера; пометка «пропущено» только выбор клиента в этом браузере.
 */
export function Connections() {
  const api = useApi();
  const me = useMe();
  const { refresh } = useSession();
  const skipped = useSkipped(me.client.id);
  const isWp = me.site?.engine === "wordpress";
  const wordpress = useLoadable(() => api.getWordPressAccess(), Boolean(me.site) && isWp);
  const blog = useLoadable(() => api.getBlog(), Boolean(me.site) && !isWp);
  const [confirming, setConfirming] = useState<ServiceId | null>(null);
  const [busy, setBusy] = useState<ServiceId | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Форма адреса сайта раскрыта не больше чем в одной карточке: на пустом экране не четыре одинаковых поля.
  const [siteFormFor, setSiteFormFor] = useState<ServiceId | null>(null);
  const [focusReq, setFocusReq] = useState<FocusReq | null>(null);

  // После действия нажатая кнопка исчезает или меняется: фокус ставим на парную кнопку или на заголовок карточки (WCAG 2.4.3).
  useLayoutEffect(() => {
    if (!focusReq) return;
    const root = document.querySelector<HTMLElement>(`[data-service="${focusReq.id}"]`);
    const el = root?.querySelector<HTMLElement>(`[data-act="${focusReq.act}"]`) ?? root?.querySelector<HTMLElement>("[data-heading]");
    el?.focus();
    setFocusReq(null);
  }, [focusReq]);

  const views = serviceViews(me, skipped, { wordpress: me.site && isWp ? wordpress : undefined, blog: me.site && !isWp ? blog : undefined });
  const sum = summary(views);
  const first = firstOpenService(views);
  const guideTo = `/connect?step=${first ?? (skipped.has("access") ? "done" : "access")}&guided=1`;

  const ya = yandex(me);
  const yaStatus = CONNECTION_STATUS[ya?.status ?? "not_connected"];
  const yaConnect = () => void beginConnect(api).catch((e) => setError(errorText(e)));

  function mark(v: ServiceView, on: boolean) {
    if (!setSkipped(me.client.id, v.id, on)) toast("Браузер не дал запомнить пометку: после закрытия страницы она пропадет");
    else toast(on ? `Пропущено: ${v.title}. Вернуться можно в любой момент` : `Возвращено в список: ${v.title}`);
    setFocusReq({ id: v.id, act: on ? "unskip" : "skip" });
  }

  async function disconnect(id: "metrika" | "webmaster") {
    if (!me.site) return;
    setBusy(id);
    setError(null);
    try {
      await api.saveSite({
        url: me.site.url,
        engine: me.site.engine,
        metrika_counter_id: id === "metrika" ? null : me.site.metrika_counter_id,
        webmaster_host_id: id === "webmaster" ? null : me.site.webmaster_host_id,
      });
      setSkipped(me.client.id, id, false); // клиент отключил сам: устаревшая пометка «пропущено» не нужна
      await refresh();
      setConfirming(null);
      toast(id === "metrika" ? "Счетчик отключен" : "Сайт Вебмастера отключен");
      setFocusReq({ id, act: "heading" });
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <PageHead
        title="Подключения"
        sub={`Подключайте в любом порядке, пропускайте и возвращайтесь позже. Подключено: ${sum.connected} из ${sum.total}${sum.skipped ? `, пропущено: ${sum.skipped}` : ""}. Пароли в кабинет не вводятся, доступ к Яндексу только на чтение.`}
      >
        <Link className="btn" to={guideTo}>
          Пройти по шагам
        </Link>
      </PageHead>
      {error && <Banner kind="crit">{error}</Banner>}
      <div className="wizard">
        <section className="card stack" aria-labelledby="c-yandex" data-service="yandex">
          <div className="row-between">
            <div style={{ flex: "1 1 240px", minWidth: 0 }}>
              <h2 id="c-yandex" data-heading tabIndex={-1} style={{ fontSize: 18 }}>
                Доступ к Яндексу
              </h2>
              <p className="small muted">Один доступ на Метрику и Вебмастер. Отозвать его можно в любой момент в «Настройках».</p>
            </div>
            <Badge tone={yaStatus.tone}>{yaStatus.label}</Badge>
          </div>
          {needsYandexHint(me) && <p className="small muted">{EMAIL_USER_YANDEX_HINT}</p>}
          {ya?.status !== "connected" && (
            <div className="row">
              <button className="btn primary" onClick={yaConnect}>
                {ya && ya.status !== "not_connected" ? "Подключить заново" : "Подключить Яндекс"}
              </button>
            </div>
          )}
        </section>

        {views.map((v) => (
          <ServiceCard
            key={v.id}
            v={v}
            confirming={confirming === v.id}
            busy={busy === v.id}
            onRetry={v.id === "access" && wordpress.status === "failed" ? wordpress.retry : v.id === "blog" && blog.status === "failed" ? blog.retry : undefined}
            siteFormOpen={siteFormFor === v.id}
            onOpenSiteForm={() => setSiteFormFor(v.id)}
            onSiteSaved={() => {
              setSiteFormFor(null);
              setFocusReq({ id: "site", act: "heading" });
            }}
            onSkip={(on) => mark(v, on)}
            onAskDisconnect={() => {
              setConfirming(v.id);
              setFocusReq({ id: v.id, act: "confirm" });
            }}
            onCancel={() => {
              setConfirming(null);
              setFocusReq({ id: v.id, act: "disconnect" });
            }}
            onDisconnect={() => void disconnect(v.id as "metrika" | "webmaster")}
          />
        ))}
      </div>
    </>
  );
}

function ServiceCard({
  v,
  confirming,
  busy,
  onRetry,
  siteFormOpen,
  onOpenSiteForm,
  onSiteSaved,
  onSkip,
  onAskDisconnect,
  onCancel,
  onDisconnect,
}: {
  v: ServiceView;
  confirming: boolean;
  busy: boolean;
  onRetry?: () => void;
  siteFormOpen: boolean;
  onOpenSiteForm: () => void;
  onSiteSaved: () => void;
  onSkip: (on: boolean) => void;
  onAskDisconnect: () => void;
  onCancel: () => void;
  onDisconnect: () => void;
}) {
  const label = STATE_LABEL[v.state];
  const isSkipped = v.state === "skipped";
  const canSkip = v.skippable && !isSkipped && (v.state === "not_connected" || v.state === "in_progress" || v.state === "no_data");
  // «Отключить» только у подключенного: при «нужно действие» главное дело это исправить подключение.
  const canDisconnect = v.canDisconnect && v.state === "connected";
  const heading = `c-${v.id}`;
  return (
    <section className="card stack" aria-labelledby={heading} data-service={v.id} data-state={v.state}>
      <div className="row-between">
        <div style={{ flex: "1 1 240px", minWidth: 0 }}>
          <h2 id={heading} data-heading tabIndex={-1} style={{ fontSize: 18 }}>
            {v.title}
          </h2>
          <p className="small muted">{v.about}</p>
        </div>
        <Badge tone={label.tone}>{label.label}</Badge>
      </div>
      {v.note && (
        <p className="small" style={{ overflowWrap: "anywhere" }}>
          {v.note}
        </p>
      )}
      {v.needsSite && !isSkipped && siteFormOpen && <QuickSite autoFocus onSaved={onSiteSaved} />}
      <div className="row">
        {v.needsSite ? (
          !siteFormOpen &&
          !isSkipped && (
            <button className="btn primary" onClick={onOpenSiteForm}>
              Указать сайт здесь
            </button>
          )
        ) : (
          <Link className="btn primary" to={TARGET[v.id]}>
            {primaryLabel(v)}
          </Link>
        )}
        {v.needsSite && isSkipped && (
          <Link className="btn" to={TARGET.site}>
            Указать сайт
          </Link>
        )}
        {onRetry && (
          <button className="btn" onClick={onRetry}>
            Повторить
          </button>
        )}
        {canSkip && (
          <button className="btn ghost" data-act="skip" onClick={() => onSkip(true)}>
            Пропустить
          </button>
        )}
        {isSkipped && (
          <button className="btn ghost" data-act="unskip" onClick={() => onSkip(false)}>
            Не пропускать
          </button>
        )}
        {canDisconnect && !confirming && (
          <button className="btn ghost" data-act="disconnect" onClick={onAskDisconnect}>
            Отключить
          </button>
        )}
      </div>
      {confirming && (
        <div className="stack" role="group" aria-label={`Отключить: ${v.title}`}>
          <p className="small">
            {v.id === "metrika" ? "Мы перестанем читать выбранный счетчик." : "Мы перестанем читать выбранный сайт в Вебмастере."} Доступ к Яндексу остается, его можно отозвать в «Настройках».
          </p>
          <div className="row">
            <button className="btn primary" data-act="confirm" disabled={busy} onClick={onDisconnect}>
              {busy ? "Отключаем…" : "Да, отключить"}
            </button>
            <button className="btn ghost" disabled={busy} onClick={onCancel}>
              Отмена
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
