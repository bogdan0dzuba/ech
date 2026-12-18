import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import type { Ga4Property, GoogleDiscoverResponse, GoogleSiteInput, GoogleSource, GscSite } from "../api/types";
import { beginGoogleConnect } from "../auth/login";
import { useMe, useSession } from "../auth/session";
import { LEGAL } from "../config";
import { googleErrorText } from "../errors";
import type { GoogleOffers } from "../google";
import { GA4_ABOUT, GA4_CONSENT_LABEL, GA4_ONLY_EXISTING, GA4_WHY_NOT_ALL, GOOGLE_DISCONNECT_ERASES, GOOGLE_NOW, GOOGLE_PERMISSIONS_URL, GOOGLE_REVOKE_OK, GOOGLE_REVOKE_UNCONFIRMED, google, googleActive, googleAddAdvice, googleAvailable, googleGrants, googleNotOfferedText, googleOffers, googlePartialText, googleReasonText, googleReconnectLoses, googleSourceErrorText, gscLabel } from "../google";
import { isOwner } from "../roles";
import { hostOf } from "../wizard";
import { clearDiscoverCache, getDiscover, isGoogleDiscover, putDiscover, withSelectedGoogle } from "../discoverCache";
import { resourceKind, splitResources, LIST_CUT_AT, savedOutsideCutList, TRYABLE_NOTE, TRYABLE_TITLE, tryableNote, type ResourceFlags } from "../resources";
import { OtherAccount, OthersToggle, ResourceNote, StaleChoice } from "./ResourceParts";
import { GoogleSetup, googleNeeds } from "./GoogleSetup";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, toast } from "../ui/kit";
import { CONNECTION_STATUS } from "../ui/status";

/** Подробности о данных Google для тех, кто хочет знать больше: под раскрытием, чтобы шаг читался одной строкой. */
function GoogleMore() {
  return (
    <details className="small muted">
      <summary>Подробнее</summary>
      <p>Это отдельный доступ к данным, а не вход в кабинет через Google. {GOOGLE_NOW}</p>
    </details>
  );
}

/** Ссылка на политику конфиденциальности рядом с подключением Google: открывается в новой вкладке. */
function GooglePolicyLink() {
  return (
    <p className="small muted">
      <a href={LEGAL.policyUrl} target="_blank" rel="noopener noreferrer">
        Политика конфиденциальности
      </a>
    </p>
  );
}

/** Экран Google «приложение не проверено» (Issue #557): Google показывает его при чувствительном праве GA4
 * (`analytics.readonly`), пока приложение не прошло проверку прав (решение 108, Issue #359). Право Search Console
 * (`webmasters.readonly`) не чувствительное, поэтому без согласия на GA4 (решение 802) экрана нет и пояснения тоже.
 * Названия ссылок Google на этом экране не сверены живьем: называем только «Дополнительные настройки» и переход к Echo AI. */
export const GOOGLE_UNVERIFIED_NOTE =
  "С доступом к GA4 Google может показать экран о том, что приложение не прошло проверку Google: наше приложение ее еще не прошло. Чтобы продолжить, нажмите на этом экране «Дополнительные настройки» и ссылку перехода к Echo AI. Доступ только на чтение, отключить его можно в любой момент.";

function GoogleUnverifiedNote() {
  return (
    <p className="small muted" data-google-unverified>
      {GOOGLE_UNVERIFIED_NOTE}
    </p>
  );
}

/** Кнопка «Подключить Google»: уводит на согласие Google. Показывать только при `Me.google_available` или когда подключение уже есть. */
function useGoogleConnect(back?: string | null) {
  const api = useApi();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Назад из Google браузер может вернуть страницу из кэша: кнопка не должна остаться заблокированной.
  useEffect(() => {
    const back = (e: PageTransitionEvent) => e.persisted && setBusy(false);
    window.addEventListener("pageshow", back);
    return () => window.removeEventListener("pageshow", back);
  }, []);
  /** ga4: просить и право на GA4 (клиент согласился или право уже выдано и терять его нельзя, решение 802). */
  async function start(ga4 = false) {
    setBusy(true);
    setError(null);
    try {
      await beginGoogleConnect(api, back, ga4);
    } catch (e) {
      setError(googleErrorText(e));
      setBusy(false);
    }
  }
  return { busy, error, start };
}

/** Подсказка про выданные права: честно, что выдано, а что нет. */
function GrantList({ conn, offers }: { conn: ReturnType<typeof google>; offers: GoogleOffers }) {
  const g = googleGrants(conn);
  // Сервис, который сервер не предлагает, и не выдан: это не «не выдан клиентом», а «пока не подключаем».
  const word = (v: boolean | null, offered: boolean) => (v === null ? "нет данных" : v ? "доступ выдан" : offered ? "доступ не выдан" : "пока не подключаем");
  // GA4 необязателен (решение 802): невыданное право на него не недостача, а «по желанию».
  const gaWord = g.ga4 === false && offers.ga4 ? "не подключен (по желанию, только с вашего согласия)" : word(g.ga4, offers.ga4);
  return (
    <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
      <li>Search Console: {word(g.gsc, offers.gsc)}</li>
      <li>GA4: {gaWord}</li>
    </ul>
  );
}

/** Карточка Google в настройках: состояние, выданные права, выбор, подключение и отключение. Без Google на сервере и без подключения карточки нет. */
export function GoogleCard() {
  const api = useApi();
  const me = useMe();
  const { refresh } = useSession();
  const g = google(me);
  const owner = isOwner(me);
  const connect = useGoogleConnect();
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [unconfirmed, setUnconfirmed] = useState(false);

  const active = googleActive(g);
  if (!me.google_available && !active && !unconfirmed) return null;
  const st = CONNECTION_STATUS[g?.status ?? "not_connected"];
  const offers = googleOffers(me);
  // Что доступно клиенту: предлагаемое плюс уже выданное (решение 103, п. 2). «Пока не подключаем» только для не предлагаемого и не выданного.
  const reach = googleAvailable(me);
  const site = me.site;
  // GA4 новое согласие просит только при выбранном ресурсе (сервер добавит его сам, решение 802); выданное раньше право без ресурса согласием не считается.
  const partial = googlePartialText(g, offers, Boolean(site?.ga4_property_id));

  async function revoke() {
    setBusy(true);
    setError(null);
    try {
      const r = await api.revokeGoogle();
      // Токены уже стерты: итог показываем сразу, даже если перечитать состояние не получится.
      setConfirm(false);
      setUnconfirmed(!r.google_revoked);
      if (r.google_revoked) toast(GOOGLE_REVOKE_OK);
    } catch (e) {
      setError(googleErrorText(e));
      setBusy(false);
      return;
    }
    // Отключено: сбой перечитывания состояния не должен выглядеть как сбой отключения.
    try {
      await refresh();
    } catch {
      toast("Google отключен. Обновите страницу, чтобы увидеть новое состояние.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card stack" aria-labelledby="g-h">
      <div className="panel-title">
        <h2 id="g-h">Google: Search Console и GA4</h2>
        <Badge tone={st.tone}>{st.label}</Badge>
      </div>
      <p className="small muted">По желанию. Доступ только на чтение, это не вход в кабинет.</p>
      <GoogleMore />
      <GooglePolicyLink />
      {active && (
        <>
          <GrantList conn={g} offers={offers} />
          <p className="small muted">
            Сайт Search Console: {site?.gsc_site_url ? gscLabel(site.gsc_site_url).title : "не выбран"}. Ресурс GA4: {site?.ga4_property_id ? `№${site.ga4_property_id}` : "не подключен (по желанию)"}. Обновлено: {fmtDate(g?.updated_at)}.
          </p>
        </>
      )}
      {g?.status === "action_required" && <Banner kind="warn">{googleReasonText(g.reason, reach, me.google_available === true || me.membership_role !== "owner")}</Banner>}
      {partial && <Banner kind="info">{partial}</Banner>}
      {active && g?.status === "connected" && (!reach.gsc || !reach.ga4) && <p className="small muted">{googleNotOfferedText(reach.gsc ? "ga4" : "gsc")}</p>}
      {unconfirmed && g?.status !== "connected" && g?.status !== "action_required" && (
        <Banner kind="warn">
          {GOOGLE_REVOKE_UNCONFIRMED}{" "}
          <a href={GOOGLE_PERMISSIONS_URL} target="_blank" rel="noopener noreferrer">
            Открыть доступы в аккаунте Google
          </a>
          .
        </Banner>
      )}
      {active && <p className="xs faint">Пока Google подключен, он может помешать объединить этот аккаунт с другим: если сервис откажет в объединении, сначала отключите Google.</p>}
      {(error || connect.error) && <Banner kind="crit">{error ?? connect.error}</Banner>}
      {owner && !me.google_available && g?.status === "action_required" && <Banner kind="info">Подключение Google сейчас недоступно: заново подключить пока нельзя. Отключить Google можно кнопкой ниже.</Banner>}
      {!owner && <Banner kind="info">Google подключает и отключает только владелец клиента.</Banner>}
      {owner && !confirm && (
        <div className="row">
          {g?.status === "connected" && (
            <Link className="btn" to="/connect?step=google">
              Выбрать сайт
            </Link>
          )}
          {me.google_available && g?.status !== "connected" && (
            <button className="btn primary" disabled={connect.busy} onClick={() => void connect.start(false)}>
              {connect.busy ? "Переходим в Google…" : active ? "Подключить Google заново" : "Подключить Google"}
            </button>
          )}
          {active && (
            <button className="btn danger" onClick={() => setConfirm(true)}>
              Отключить Google
            </button>
          )}
        </div>
      )}
      {/* Ресурс GA4 уже выбран: сервер сам попросит и GA4 (google_routes, решение 802), значит, Google может показать экран о проверке */}
      {owner && !confirm && me.google_available && g?.status !== "connected" && me.site?.ga4_property_id && <GoogleUnverifiedNote />}
      {confirm && (
        <Banner kind="warn">
          <b>Отключить Google?</b> {GOOGLE_DISCONNECT_ERASES}
          <span className="row" style={{ marginTop: 10 }}>
            <button className="btn danger sm" onClick={() => void revoke()} disabled={busy}>
              {busy ? "Отключаем…" : "Да, отключить"}
            </button>
            <button className="btn ghost sm" onClick={() => setConfirm(false)} disabled={busy}>
              Не отключать
            </button>
          </span>
        </Banner>
      )}
    </section>
  );
}

type DiscoverState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "failed"; message: string; code: string }
  | { status: "ready"; data: GoogleDiscoverResponse; /** Повтор не удался (например 429), показан прежний список. */ staleNote: string | null };

export type GoogleDiscover = { state: DiscoverState; retry: () => void };

/**
 * Последний удачный ответ поиска помнится во вкладке (src/discoverCache.ts): сервер пускает один поиск в 15 секунд (429), и при повторном
 * заходе в шаг (обновление страницы, «Назад», возврат от Google) мы показываем прежний список, а не пустой сбой (Issue #576).
 * Ключ: клиент, подключение (updated_at и выданные права), сайт.
 */
/** Для тестов: забыть прежние ответы. */
export function resetGoogleDiscoverCache() {
  clearDiscoverCache();
}

/**
 * Поиск сайтов Search Console и ресурсов GA4: один раз на мастер (хук живет в мастере, а не в шаге), повтор по кнопке.
 * Последний удачный ответ не теряется: сервер пускает один поиск в 15 секунд (429), тогда остается прежний список с подсказкой.
 */
export function useGoogleDiscover(enabled: boolean, siteKey: string | null = null): GoogleDiscover {
  const api = useApi();
  const me = useMe();
  // Права в ключе: после «Подключить Google с доступом к GA4» ответ без GA4 из памяти вкладки не годится, даже если время подключения то же.
  const cacheKey = `${me.client.id}|${google(me)?.updated_at ?? ""}|${(google(me)?.scopes ?? []).join(" ")}|${siteKey ?? ""}`;
  const cacheRef = useRef(cacheKey);
  cacheRef.current = cacheKey;
  const siteRef = useRef(me.site);
  siteRef.current = me.site;
  const [state, setState] = useState<DiscoverState>({ status: "idle" });
  const started = useRef(false);
  const keyRef = useRef(siteKey);
  const seq = useRef(0);
  // Есть ли на экране список: тогда 429 оставляет его с подсказкой, и повторять самим незачем.
  const shown = useRef(false);
  shown.current = state.status === "ready";
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);
  const run = useCallback((force: boolean, auto = false) => {
    if (timer.current) clearTimeout(timer.current);
    const mine = ++seq.current;
    // Свежий ответ (моложе интервала сервера) показываем без запроса; явное «Повторить» всегда идет на сервер.
    const hit = force ? null : getDiscover<GoogleDiscoverResponse>("google", cacheRef.current, isGoogleDiscover);
    if (hit?.fresh) {
      setState({ status: "ready", data: withSelectedGoogle(hit.data, siteRef.current), staleNote: null });
      return;
    }
    setState((s) => (s.status === "ready" ? s : { status: "loading" }));
    api.discoverGoogle().then(
      (data) => {
        if (mine !== seq.current) return;
        putDiscover("google", cacheRef.current, data);
        setState({ status: "ready", data, staleNote: null });
      },
      (e) => {
        if (mine !== seq.current) return;
        const message = googleErrorText(e);
        const code = e instanceof ApiRequestError ? e.code : "";
        // Подключение нужно выдать заново: прежний список уже недействителен, показываем состояние сбоя с кнопкой подключения.
        const dead = code === "reconnect_needed" || code === "not_connected";
        const cached = code === "rate_limited" ? getDiscover<GoogleDiscoverResponse>("google", cacheRef.current, isGoogleDiscover)?.data : undefined;
        // Показать нечего (новая вкладка, кэш пуст), а поиск запускали секунды назад: один раз повторяем сами, когда пройдет
        // интервал сервера, как у Яндекса (Issue #695). Повторный отказ показываем как раньше, без бесконечных повторов.
        if (code === "rate_limited" && !cached && !shown.current && !auto) {
          timer.current = setTimeout(() => {
            if (mine === seq.current) run(true, true);
          }, 16000);
          return;
        }
        setState((s) => (s.status === "ready" && !dead ? { ...s, staleNote: message } : cached ? { status: "ready", data: withSelectedGoogle(cached, siteRef.current), staleNote: message } : { status: "failed", message, code }));
      },
    );
  }, [api]);
  // Адрес сайта сменился (например, на шаге «Сайт»): список, отметки «Совпадает» и предвыбор прежнего домена не показываем, ищем заново.
  useEffect(() => {
    if (keyRef.current !== siteKey) {
      keyRef.current = siteKey;
      started.current = false;
      seq.current++;
      setState({ status: "idle" });
    }
  }, [siteKey]);
  useEffect(() => {
    if (enabled && !started.current) {
      started.current = true;
      run(false);
    }
  }, [enabled, siteKey, run]);
  const retry = useCallback(() => run(true), [run]);
  return { state, retry };
}

/**
 * Что выбрано заранее: уже сохраненное (даже если его нет в списке нового доступа: молча его не снимаем, радио при этом
 * ничем не отмечено, а снять можно явно), иначе подходящее к сайту (одно), иначе ничего.
 */
export function initialPick<T>(items: T[], saved: string | null, id: (x: T) => string, eligible: (x: T) => boolean, suggested: (x: T) => boolean): string | null {
  if (saved) return saved;
  const s = items.filter((x) => eligible(x) && suggested(x));
  return s.length === 1 ? id(s[0]) : null;
}

/** Номер ресурса GA4, введенный вручную: только цифры без ведущего нуля (как PROPERTY_RE на сервере); «properties/…» и «№» допускаем. */
export function manualPropertyId(raw: string): string | null {
  const m = /^(?:properties\/|№\s*)?([1-9][0-9]{0,19})$/.exec(raw.trim());
  return m ? m[1] : null;
}

function PickBlock<T extends ResourceFlags>({
  result,
  legend,
  name,
  none,
  noFit,
  notGranted,
  notOffered,
  items,
  id,
  value,
  onPick,
  canPick,
  staleWhat,
  staleNone,
  replaceLabel,
  render,
  saved,
  savedLabel,
  onClear,
  clearing,
  checkOnSave = false,
}: {
  result: GoogleSource<T>;
  legend: string;
  name: string;
  none: React.ReactNode;
  /** На аккаунте есть ресурсы, но ни один не подходит к сайту. */
  noFit: React.ReactNode;
  notGranted: React.ReactNode;
  notOffered: React.ReactNode;
  items: T[];
  id: (x: T) => string;
  value: string | null;
  /** undefined: вернуть выбор по умолчанию (сохраненный или единственный подходящий). */
  onPick: (v: string | null | undefined) => void;
  /** Дополнительное условие выбора (сайт подтвержден в Search Console). */
  canPick?: (x: T) => boolean;
  staleWhat: (x: T) => React.ReactNode;
  staleNone: React.ReactNode;
  replaceLabel: (x: T) => React.ReactNode;
  render: (x: T) => React.ReactNode;
  /** Выбор, уже сохраненный в кабинете. */
  saved: string | null;
  savedLabel?: (v: string) => string;
  onClear: () => void;
  clearing: boolean;
  /** GA4: ресурсы с непрочитанным адресом сайта выбираются, принадлежность сайту сервер проверит при сохранении (Issue #704). */
  checkOnSave?: boolean;
}) {
  const [manual, setManual] = useState("");
  const manualDomId = useId();
  const manualId = manualPropertyId(manual);
  const splitNow = splitResources(items, (x) => id(x) === saved, canPick, { checkUncheckedOnSave: checkOnSave });
  // Выбор, которого на экране больше нет (после «Проверить снова» ресурс стал чужим или пропал), не остается невидимо в силе: возвращаем выбор по умолчанию.
  // Введенный вручную номер и сохраненное значение исключения.
  const shown = new Set([...splitNow.pickable, ...splitNow.tryable].map(id));
  // Группы непроверенных больше нет, поля номера тоже: введенное в нем не остается в памяти и не всплывает при возвращении группы.
  useEffect(() => {
    if (splitNow.tryable.length === 0 && manual !== "") setManual("");
  });
  useEffect(() => {
    if (result.status === "ok" && value !== null && value !== saved && !(splitNow.tryable.length > 0 && value === manualId) && !shown.has(value)) onPick(undefined);
  });
  const savedRow = saved && result.status !== "ok" && (
    <div className="row-between">
      <span className="small">Сейчас выбрано: <b>{savedLabel ? savedLabel(saved) : saved}</b></span>
      <button type="button" className="btn sm ghost" disabled={clearing} onClick={onClear}>
        {clearing ? "Снимаем…" : "Снять выбор"}
      </button>
    </div>
  );
  if (result.status === "not_granted")
    return (
      <div className="stack">
        <b>{legend}</b>
        <Banner kind="info">{notGranted}</Banner>
        {savedRow}
      </div>
    );
  if (result.status === "not_offered")
    return (
      <div className="stack">
        <b>{legend}</b>
        <Banner kind="info">{notOffered}</Banner>
        {savedRow}
      </div>
    );
  if (result.status === "error")
    return (
      <div className="stack">
        <b>{legend}</b>
        <Banner kind="crit">{googleSourceErrorText(result.error)}</Banner>
        {savedRow}
      </div>
    );
  if (result.status === "none")
    return (
      <div className="stack">
        <b>{legend}</b>
        <Banner kind="info">{none}</Banner>
        {savedRow}
      </div>
    );
  // Список длины LIST_CUT_AT обрезан: отсутствие в нем сохраненного ресурса (в том числе выбранного по номеру) ничего не доказывает.
  const missing = saved !== null && !items.some((x) => id(x) === saved) && items.length < LIST_CUT_AT;
  const cutSaved = savedOutsideCutList(items, saved, id);
  // Только подходящее к сайту (Issue #494): остальное за ссылкой, не выбирается; выбранное раньше и не подходящее не снимаем молча.
  const split = splitNow;
  return (
    <div className="stack">
      {missing && (
        <Banner kind="warn">
          Раньше выбрано <b>{saved}</b>, но на этом доступе Google такого нет. Выберите из списка или оставьте без выбора.
        </Banner>
      )}
      {cutSaved && saved !== null && (
        <div className="row-between" data-cut-saved>
          <span className="small">
            Сейчас выбрано: <b>{savedLabel ? savedLabel(saved) : saved}</b>. В показанном списке его нет: мы показываем первые {LIST_CUT_AT} ресурсов аккаунта, а выбор проверен при сохранении.
          </span>
          <button type="button" className="btn sm ghost" disabled={clearing} onClick={onClear}>
            {clearing ? "Снимаем…" : "Снять выбор"}
          </button>
        </div>
      )}
      {split.stale.map((x) => (
        <StaleChoice key={id(x)} what={staleWhat(x)} replacement={split.sole ? { label: replaceLabel(split.sole), onReplace: () => onPick(id(split.sole!)) } : null} none={staleNone} onClear={onClear} clearing={clearing} />
      ))}
      {split.list.length === 0 && split.tryable.length === 0 ? (
        <>
          <b>{legend}</b>
          {!cutSaved && <Banner kind="info">{noFit}</Banner>}
        </>
      ) : (
        <fieldset className="pick" style={{ border: 0, padding: 0, margin: 0 }}>
          <legend className="label" style={{ marginBottom: 8 }}>
            {legend}
          </legend>
          {split.list.length === 0 && !cutSaved && <Banner kind="info">{noFit}</Banner>}
          {split.list.map((x) => {
            const pickable = split.pickable.includes(x);
            return (
              <label key={id(x)}>
                <input type="radio" name={name} checked={value === id(x)} disabled={!pickable} onChange={() => onPick(id(x))} />
                <span className="grow">
                  {render(x)}
                  {!pickable && <ResourceNote x={x} />}
                </span>
              </label>
            );
          })}
          {split.tryable.length > 0 && (
            <div className="stack" data-tryable>
              <p className="small" style={{ margin: "8px 0 0" }}>
                <b>{TRYABLE_TITLE}</b> ({split.tryable.length}). {TRYABLE_NOTE}
              </p>
              {split.tryable.map((x) => (
                <label key={id(x)}>
                  <input type="radio" name={name} checked={value === id(x)} onChange={() => onPick(id(x))} />
                  <span className="grow">
                    {render(x)}
                    <div className="sub">Выбрать можно: {tryableNote}.</div>
                  </span>
                </label>
              ))}
              <div className="field">
                <label htmlFor={manualDomId}>Номер нужного ресурса (если его нет в списке)</label>
                <input
                  id={manualDomId}
                  className="input mono"
                  inputMode="numeric"
                  value={manual}
                  onChange={(e) => {
                    const v = e.target.value;
                    setManual(v);
                    const pid = manualPropertyId(v);
                    // Введенный номер стал нечитаемым: прежний введенный выбор не остается тихо в силе, возвращаем выбор по умолчанию.
                    if (pid) onPick(pid);
                    else if (manualId !== null && value === manualId) onPick(undefined);
                  }}
                  autoComplete="off"
                  spellCheck={false}
                  aria-invalid={manual.trim() !== "" && !manualId}
                  aria-describedby={`${manualDomId}-hint`}
                />
                <p id={`${manualDomId}-hint`} className="hint">
                  {manual.trim() !== "" && !manualId
                    ? "Номер ресурса состоит только из цифр: Администратор GA4, Сведения о ресурсе."
                    : manualId && value === manualId
                      ? `Выбран ресурс № ${manualId}: ${tryableNote}.`
                      : "Номер видно в GA4: Администратор, Сведения о ресурсе."}
                </p>
              </div>
            </div>
          )}
          <label>
            <input type="radio" name={name} checked={value === null} onChange={() => onPick(null)} />
            <span className="grow">Не выбирать</span>
          </label>
        </fieldset>
      )}
      <OthersToggle items={split.hidden} idOf={id} render={render} />
    </div>
  );
}

const sameDomain = <Badge tone="ok">Совпадает с вашим сайтом</Badge>;

function GscRow({ s }: { s: GscSite }) {
  const label = gscLabel(s.site_url);
  return (
    <>
      <b>{label.title}</b> {s.verified ? <Badge tone="ok">Сайт подтвержден</Badge> : <Badge tone="warn">Сайт еще не подтвержден в Search Console</Badge>} {resourceKind(s) !== "foreign" && (s.fits === true || s.suggested) && sameDomain}
      <div className="sub">{label.kind}</div>
      {!s.verified && resourceKind(s) !== "foreign" && <div className="sub">Выбрать нельзя, пока сайт не подтвержден в Search Console.</div>}
    </>
  );
}

function Ga4Row({ p }: { p: Ga4Property }) {
  const hosts = p.streams?.map((x) => hostOf(x.uri)).filter(Boolean) ?? [];
  return (
    <>
      <b>{p.name || "Без названия"}</b> <span className="mono xs muted">№ {p.property_id}</span> {resourceKind(p) !== "foreign" && (p.fits === true || p.suggested) && sameDomain}
      <div className="sub">
        {p.account ? `Аккаунт: ${p.account}. ` : ""}
        {p.streams === null ? "Адрес сайта в этом ресурсе не смотрели: совпадение с вашим сайтом неизвестно." : hosts.length > 0 ? `Адрес сайта в ресурсе: ${hosts.join(", ")}` : "Адрес сайта в ресурсе не указан."}
      </div>
    </>
  );
}

/** Флаг в sessionStorage этой вкладки; без хранилища (приватный режим) просто не запоминаем. */
function readFlag(key: string): boolean {
  try {
    return sessionStorage.getItem(key) === "1";
  } catch {
    return false;
  }
}
function writeFlag(key: string, on: boolean) {
  try {
    if (on) sessionStorage.setItem(key, "1");
    else sessionStorage.removeItem(key);
  } catch {
    // хранилище недоступно: согласие придется отметить еще раз
  }
}

/** Шаг мастера «Google»: подключение и выбор сайта Search Console и ресурса GA4 раздельно. Необязательный. */
export function GoogleStep({
  onNext,
  onBack,
  onSkip,
  discover,
  guided = true,
  back = null,
}: {
  /** saved: сохранили выбор (false: сохранять было нечего). */
  onNext: (saved: boolean) => void;
  onBack: () => void;
  /** Пропуск с пометкой «пропущено» (экран «Подключения»). Без него «Пропустить» просто идет дальше. */
  onSkip?: () => void;
  discover: GoogleDiscover;
  /** Помощник по шагам ведет дальше; открытый напрямую шаг сохраняет и возвращает на экран «Подключения». */
  guided?: boolean;
  /** Шаг мастера, на который вернуться после согласия Google (Issue #577). */
  back?: string | null;
}) {
  const api = useApi();
  const me = useMe();
  const { refresh } = useSession();
  const g = google(me);
  const connected = g?.status === "connected";
  const connect = useGoogleConnect(back);
  const { state, retry } = discover;
  const [gscPick, setGscPick] = useState<string | null | undefined>(undefined);
  const [gaPick, setGaPick] = useState<string | null | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [clearing, setClearing] = useState<"gsc" | "ga4" | null>(null);
  const [error, setError] = useState<string | null>(null);
  // GA4 необязателен (решение 802): блок выбора GA4 открывается только явным согласием клиента или если ресурс GA4 уже выбран.
  // Согласие переживает переход в Google и обратно («Подключить Google с доступом к GA4»): иначе после возврата клиента просили бы отметить его еще раз.
  // Хранится только в этой вкладке и только для этого сайта (несколько сайтов в аккаунте), снимается после сохранения ресурса или снятием галочки.
  const consentKey = `echo.ga4Consent:${me.site?.url ?? ""}`;
  const [ga4Consent, setGa4ConsentState] = useState(() => readFlag(consentKey));
  // Отметка пишется сразу: любая кнопка подключения шага Google («Подключить Google», «заново», «другой аккаунт», «с доступом к GA4»)
  // уводит в Google, и после возврата согласие должно стоять (решение 802, п. 3).
  const setGa4Consent = (on: boolean) => {
    setGa4ConsentState(on);
    writeFlag(consentKey, on);
  };

  const savedGsc = me.site?.gsc_site_url ?? null;
  const savedGa = me.site?.ga4_property_id ?? null;
  const data = state.status === "ready" ? state.data : null;
  const gscItems = data?.search_console.status === "ok" ? data.search_console.items : [];
  const gaItems = data?.analytics.status === "ok" ? data.analytics.items : [];
  // Подходящее к сайту выбираем заранее, пока у клиента нет ни одного сохраненного выбора Google: иначе снятый им ресурс вернулся бы при следующем заходе.
  const fresh = savedGsc === null && savedGa === null;
  const gscSplit = splitResources(gscItems, (x) => x.site_url === savedGsc, (x) => x.verified);
  const gaSplit = splitResources(gaItems, (x) => x.property_id === savedGa, () => true, { checkUncheckedOnSave: true });
  const gscValue = gscPick !== undefined ? gscPick : initialPick(gscSplit.pickable, savedGsc, (x) => x.site_url, () => true, () => fresh);
  // GA4 заранее не выбираем никогда: только сохраненный выбор или выбор клиента после согласия.
  const gaValue = gaPick !== undefined ? gaPick : initialPick(gaSplit.pickable, savedGa, (x) => x.property_id, () => true, () => false);
  const ga4Open = savedGa !== null || ga4Consent;

  // Подходящего нет ни в Search Console, ни в GA4: возможно, вошли не в тот аккаунт Google (Issue #578). Сбой и «не выдано» сюда не относятся.
  const gscNoFit = data?.search_console.status === "none" || (data?.search_console.status === "ok" && gscSplit.pickable.length === 0 && gscSplit.stale.length === 0);
  const gaNoFit = data?.analytics.status === "none" || (data?.analytics.status === "ok" && gaSplit.pickable.length === 0 && gaSplit.stale.length === 0 && gaSplit.tryable.length === 0 && !savedOutsideCutList(gaItems, savedGa, (x) => x.property_id));
  // GA4 не открыт: «не тот аккаунт» решаем по одному Search Console.
  const googleNoFit = me.google_available === true && me.membership_role === "owner" && gscNoFit && (!ga4Open || gaNoFit);
  const gaUnchecked = data !== null && googleNeeds(data, { gsc: savedGsc, ga4: savedGa }).ga4 === "unchecked";

  // Только то, что изменилось и что мы сами видели в списке: сервис без ответа или без права выбор не трогает.
  const body: GoogleSiteInput = {};
  if (data?.search_console.status === "ok" && gscValue !== savedGsc) body.gsc_site_url = gscValue;
  if (ga4Open && data?.analytics.status === "ok" && gaValue !== savedGa) {
    body.ga4_property_id = gaValue;
    if (gaValue !== null) body.ga4_consent = true; // блок GA4 открыт согласием или уже выбранным ресурсом: выбор делает сам клиент
  }
  const changed = Object.keys(body).length > 0;
  // Заранее выбран единственный подходящий и клиент ничего не менял: одно действие «Все верно». Сохраняется только по нажатию.
  const gscAuto = gscPick === undefined && gscValue !== null && gscValue !== savedGsc && data?.search_console.status === "ok";
  const confirmAll = changed && gscPick === undefined && gaPick === undefined && gscAuto;

  async function saveAndNext() {
    setBusy(true);
    setError(null);
    try {
      if (changed) {
        await api.saveGoogleSite(body);
        if (body.ga4_property_id) writeFlag(consentKey, false); // ресурс выбран: согласие больше не нужно хранить
        await refresh();
      }
      onNext(changed);
    } catch (e) {
      setError(googleErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function clearSaved(which: "gsc" | "ga4") {
    setClearing(which);
    setError(null);
    try {
      await api.saveGoogleSite(which === "gsc" ? { gsc_site_url: null } : { ga4_property_id: null });
      await refresh();
    } catch (e) {
      setError(googleErrorText(e));
    } finally {
      setClearing(null);
    }
  }

  const offers = googleOffers(me);
  const reach = googleAvailable(me);
  const grants = googleGrants(g);
  // Новое согласие просит GA4, только если клиент отметил согласие или ресурс GA4 уже выбран (решение 802). Право GA4, выданное раньше
  // без выбранного ресурса (до решения 802 оно просилось по умолчанию), согласием не считается: без ресурса GA4 ничего не собирается,
  // поэтому при повторном подключении без галочки оно не просится и пропадает. Выбранный ресурс сервер сохраняет сам (решение 103, п. 2).
  const askGa4 = ga4Consent || savedGa !== null;
  const partial = googlePartialText(g, offers, askGa4);
  // Повторное согласие отнимет выданное (сервер не предлагает Search Console, а он выдан): кнопку «с доступом к GA4» не даем, говорим честно (Issue #561).
  const ga4Loses = googleReconnectLoses(g, offers).length > 0;
  // Выбор ресурса GA4: блок открыт, список получен и право не снято (или ресурс уже выбран: тогда видно, что с ним).
  const gaPickShown = ga4Open && connected && data !== null && (grants.ga4 !== false || savedGa !== null);
  const needConnect = !g || g.status === "revoked" || g.status === "not_connected" || g.status === "action_required" || g.status === "error";
  const canConnect = me.google_available === true;

  return (
    <section className="card stack" aria-labelledby="sg">
      <div className="panel-title">
        <h2 id="sg" style={{ fontSize: 18 }}>
          Google: Search Console и GA4
        </h2>
        <Badge plain>По желанию</Badge>
      </div>
      <p className="muted">Доступ только на чтение, это не вход в кабинет.</p>
      <p className="small" data-gsc-what>
        <b>Search Console</b> показывает, как сайт виден в поиске Google, как Яндекс Вебмастер. Для продвижения в Google нужен он. GA4 ниже, в блоке «Дополнительно»: по желанию.
      </p>
      {connected && (
        <p className="small" data-google-now>
          Сейчас: Search Console {savedGsc && g?.status === "connected" && grants.gsc !== false ? "подключен" : "не подключен"}, GA4 {savedGa && grants.ga4 !== false ? "подключен" : "не подключен (по желанию)"}.
        </p>
      )}
      <GoogleMore />
      <GooglePolicyLink />

      {g?.status === "action_required" && <Banner kind="warn">{googleReasonText(g.reason, reach, canConnect || me.membership_role !== "owner")}</Banner>}
      {needConnect && canConnect && (
        <div className="row">
          <button className="btn primary" disabled={connect.busy} onClick={() => void connect.start(askGa4)}>
            {connect.busy ? "Переходим в Google…" : g?.status === "action_required" || g?.status === "error" ? "Подключить Google заново" : "Подключить Google"}
          </button>
        </div>
      )}
      {needConnect && canConnect && askGa4 && <GoogleUnverifiedNote />}
      {needConnect && !canConnect && <Banner kind="info">Подключение Google сейчас недоступно.</Banner>}
      {partial && <Banner kind="info">{partial}</Banner>}

      {connected && state.status === "loading" && <LoadingBlock rows={2} label="Ищем сайты Search Console и ресурсы GA4 на вашем доступе" />}
      {connected && state.status === "failed" && (
        <>
          <ErrorState title="Не удалось найти сайты и ресурсы" hint={state.message} onRetry={retry} />
          {(state.code === "reconnect_needed" || state.code === "not_connected") && canConnect && (
            <div className="row">
              <button className="btn primary" disabled={connect.busy} onClick={() => void connect.start(askGa4)}>
                Подключить Google заново
              </button>
            </div>
          )}
          {(state.code === "reconnect_needed" || state.code === "not_connected") && canConnect && askGa4 && <GoogleUnverifiedNote />}
        </>
      )}
      {connected && data && (
        <>
          {state.status === "ready" && state.staleNote && <Banner kind="info">{state.staleNote}</Banner>}
          <PickBlock<GscSite>
            result={data.search_console}
            legend="Сайт в Search Console"
            name="Сайт в Search Console"
            none={<>В Search Console на этом аккаунте Google сайтов нет.</>}
            noFit={<>Подходящего сайта нет: добавьте его по шагам ниже или подключите позже.</>}
            notGranted={<>Доступ к Search Console вы не выдали. {googleAddAdvice(g, offers, askGa4)}</>}
            notOffered={<>{googleNotOfferedText("gsc")}</>}
            items={gscItems}
            id={(x) => x.site_url}
            value={gscValue}
            onPick={setGscPick}
            canPick={(x) => x.verified}
            staleWhat={(x) => <>Выбранный сайт Search Console {gscLabel(x.site_url).title}</>}
            staleNone={<>Подходящего сайта на этом аккаунте Google нет: добавьте и подтвердите нужный сайт в Search Console или подключите позже.</>}
            replaceLabel={(x) => <>{gscLabel(x.site_url).title}</>}
            render={(x) => <GscRow s={x} />}
            saved={savedGsc}
            savedLabel={(v) => gscLabel(v).title}
            onClear={() => void clearSaved("gsc")}
            clearing={clearing === "gsc"}
          />
          {googleNoFit && <OtherAccount service="google" busy={connect.busy} onSwitch={() => void connect.start(askGa4)} />}
          {googleNoFit && askGa4 && <GoogleUnverifiedNote />}
          {me.site?.url && <GoogleSetup data={data} siteUrl={me.site.url} saved={{ gsc: savedGsc, ga4: savedGa }} checkAccount={googleNoFit} onCheck={retry} ga4={ga4Open} />}
          {(data.search_console.status === "error" || (ga4Open && data.analytics.status === "error")) && (
            <div className="row">
              <button className="btn" onClick={retry}>
                Повторить поиск
              </button>
            </div>
          )}
        </>
      )}

      <section className="stack" aria-labelledby="sg-ga4" data-ga4-extra>
        <div className="panel-title">
          <h3 id="sg-ga4" style={{ fontSize: 16, margin: 0 }}>
            Дополнительно: Google Analytics 4 (GA4)
          </h3>
          <Badge plain>По желанию, только с вашего согласия</Badge>
        </div>
        <p className="small" data-ga4-what>
          {GA4_ABOUT}
        </p>
        <details className="small" data-ga4-why>
          <summary>Почему GA4 подключен не у всех</summary>
          <p>{GA4_WHY_NOT_ALL}</p>
          <p>{GA4_ONLY_EXISTING}</p>
        </details>
        {savedGa === null && reach.ga4 && (
          <label className="row small" style={{ alignItems: "flex-start", gap: 8 }} data-ga4-consent>
            <input type="checkbox" checked={ga4Consent} onChange={(e) => setGa4Consent(e.target.checked)} />
            <span>{GA4_CONSENT_LABEL}</span>
          </label>
        )}
        {!reach.ga4 && !gaPickShown && <p className="small">{googleNotOfferedText("ga4")}</p>}
        {ga4Open && reach.ga4 && connected && grants.ga4 === false && savedGa === null && (
          <div className="stack" data-ga4-connect>
            <p className="small" style={{ margin: 0 }}>
              Доступ к GA4 вы не выдали.{" "}
              {ga4Loses ? googleAddAdvice(g, offers) : offers.gsc ? "Подключите Google еще раз с доступом к GA4: Google попросит доступ к Search Console и GA4, отметьте оба." : "Подключите Google еще раз и отметьте доступ к GA4."}
            </p>
            {!ga4Loses && canConnect && me.membership_role === "owner" && (
              <div className="row">
                <button
                  className="btn"
                  disabled={connect.busy}
                  onClick={() => void connect.start(true)}
                >
                  {connect.busy ? "Переходим в Google…" : "Подключить Google с доступом к GA4"}
                </button>
              </div>
            )}
            {!ga4Loses && canConnect && me.membership_role === "owner" && <GoogleUnverifiedNote />}
          </div>
        )}
        {ga4Open && reach.ga4 && needConnect && canConnect && <p className="small">При подключении Google выше мы попросим и доступ к GA4.</p>}
        {gaPickShown && data && (
          <PickBlock<Ga4Property>
            result={data.analytics}
            legend="Ресурс в GA4"
            name="Ресурс в GA4"
            none={<>В GA4 на этом аккаунте Google ресурсов нет. Ставить новый счетчик мы не предлагаем: подключаем только уже установленный.</>}
            noFit={gaUnchecked ? <>Автоматически подобрать ресурс для сайта не удалось. Новый пока не создавайте: выберите нужный из списка ниже или введите его номер.</> : <>Подходящего ресурса для вашего сайта на этом аккаунте Google нет. Ставить новый счетчик мы не предлагаем: подключаем только уже установленный.</>}
            notGranted={<>Доступ к GA4 вы не выдали. {googleAddAdvice(g, offers)}</>}
            notOffered={<>{googleNotOfferedText("ga4")}</>}
            items={gaItems}
            id={(x) => x.property_id}
            value={gaValue}
            onPick={setGaPick}
            staleWhat={(x) => <>Выбранный ресурс GA4 «{x.name || "Без названия"}» № {x.property_id}</>}
            staleNone={<>Подходящего ресурса на этом аккаунте Google нет: выберите другой или снимите выбор.</>}
            replaceLabel={(x) => <>«{x.name || "Без названия"}» № {x.property_id}</>}
            render={(x) => <Ga4Row p={x} />}
            saved={savedGa}
            savedLabel={(v) => `№${v}`}
            onClear={() => void clearSaved("ga4")}
            clearing={clearing === "ga4"}
            checkOnSave
          />
        )}
      </section>

      {(error || connect.error) && <Banner kind="crit">{error ?? connect.error}</Banner>}
      <div className="row">
        <button className="btn primary" disabled={busy} onClick={() => void saveAndNext()}>
          {busy ? "Сохраняем…" : confirmAll ? "Все верно" : guided ? (changed ? "Сохранить и дальше" : "Дальше") : "Сохранить"}
        </button>
        <button className="btn ghost" disabled={busy} onClick={onSkip ?? (() => onNext(false))}>
          Пропустить, подключу позже
        </button>
        <button className="btn ghost" disabled={busy} onClick={onBack}>
          {guided ? "Назад" : "К подключениям"}
        </button>
      </div>
    </section>
  );
}
