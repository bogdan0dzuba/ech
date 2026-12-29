import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type SiteSetup, type SiteSetupAction, type SiteSetupOp } from "../api/types";
import { beginConnect } from "../auth/login";
import { useMe, useSession, useTeam } from "../auth/session";
import { CONNECTIONS_PATH } from "../connectReturn";
import { errorText } from "../errors";
import { setSkipped, type Loadable } from "../connections";
import { expectedButHost, isSiteChanged } from "../expectedSite";
import { isOwner } from "../roles";
import { badge, blogLag, codeSteps, common, consentStale, developerTask, INSTALL_BLOG, INSTALL_REPO, missingConsent, needText, connectionMark, onSetupChanged, opView, pluginSteps, pluginValues, setupChanged, setupErrorText, snippet, startActions, STEPS, WORDS } from "../siteSetup";
import { Badge, Banner, fmtDate, toast } from "../ui/kit";
import { CopyForAi } from "./CopyForAi";
import { CopyButton } from "./ProviderGuide";
import { withContact } from "../ui/contact";

const POLL_MS = 5000;
const WAIT_MS = 15000; // ждем клиента (Яндекс еще не подключен) или обхода сервера (настройка идет сама)

type Load = { status: "loading"; place?: string } | { status: "failed"; place: string } | { status: "ready"; place: string; data: SiteSetup | null };

/**
 * «Настройка сайта» в «Подключениях» (Issue #1207): что сделано, что делаем сами, что нужно от человека. Одна главная кнопка,
 * журнал изменений с отменой. Сайт и аккаунт клиента меняет только сервер и только по показанному здесь согласию.
 */
export function SiteSetupCard({ onState, quiet = false }: { onState?: (state: Loadable<SiteSetup | null>) => void; quiet?: boolean } = {}) {
  const api = useApi();
  const me = useMe();
  const { refreshQuiet } = useSession();
  const owner = isOwner(me);
  const [loaded, setView] = useState<Load>({ status: "loading" });
  const [opened, setOpened] = useState(false); // законченную настройку раскрыли
  const [stale, setStale] = useState(false); // перечитать не вышло: на экране прежние сведения
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Счетчик записан, а карточка после записи не прочиталась: показываем это и повторяем только чтение.
  const place = `${me.client.id}|${me.site?.url}`;
  const view: Load = loaded.place === place ? loaded : { status: "loading" }; // карточку прежнего сайта не показываем
  const here = useRef(place);
  here.current = place;
  const [written, setWritten] = useState<{ place: string; id: string } | null>(null);
  const saved = written?.place === place ? written.id : null;
  const alive = useRef(true);
  const known = useRef<string | null>(null);
  const site = me.site ? `${me.client.id}|${me.site.url}|${me.site.engine}|${me.site.metrika_counter_id}` : null;

  const status = useRef<string | null>(null);
  const passing = useRef(false); // ошибка кнопки «Проверить сейчас» о ходе проверки, а не о том, что не сделано
  // Ответ чтения, начатого до нажатия, старше ответа на нажатие: его не показываем. Во время нажатия новых чтений нет,
  // но не дольше WAIT_MS: зависший запрос не должен остановить обновление. acting: когда нажали, 0 значит «не ждем».
  const acting = useRef(0);
  const acts = useRef(0);
  const missed = useRef(false);
  const reads = useRef(0);
  const shownRead = useRef(0); // номер чтения на экране: начатое раньше него его не заменяет

  // Без смены экрана: сбой /api/me стер бы выданную ссылку клиенту рядом (№1206). Не вышло: повторяем сами, карточка
  // законченной настройки сервер больше не опрашивает.
  const again = useRef<number | undefined>(undefined);
  const sync = useCallback(() => {
    window.clearTimeout(again.current);
    void refreshQuiet().then((done) => {
      if (!done && alive.current) again.current = window.setTimeout(sync, 15000);
    });
  }, [refreshQuiet]);
  useEffect(() => () => window.clearTimeout(again.current), []);

  const accept = useCallback(
    (data: SiteSetup | null) => {
      if (!alive.current) return;
      // «Не запущена» или «только что проверяли» рядом с «Готово» спорят. Отказы остальных кнопок остаются.
      if (passing.current && status.current !== null && data !== null && status.current !== data.status) setError(null);
      setWritten(null);
      setStale(false);
      status.current = data?.status ?? null;
      setView({ status: "ready", place: here.current, data });
      // Сервер нашел счетчик, добавил или подтвердил сайт: строки «Подключений» выше берут это из /api/me.
      const mark = data ? `${data.values.counter_id}|${data.steps.webmaster}|${data.values.verification_code}` : null;
      if (known.current !== null && mark !== null && known.current !== mark) sync();
      known.current = mark;
    },
    [sync],
  );
  const read = useCallback(async () => {
    const mine = acts.current;
    const from = here.current;
    const number = ++reads.current;
    const current = () => mine === acts.current && from === here.current && number > shownRead.current;
    try {
      const fresh = await api.getSiteSetup();
      if (!current()) return;
      shownRead.current = number;
      accept(fresh);
    } catch {
      if (!alive.current || !current()) return;
      setView((v) => (v.status === "ready" && v.place === from ? v : { status: "failed", place: from }));
      setStale(true);
    }
  }, [api, accept]);
  const load = useCallback(async () => {
    if (acting.current && Date.now() - acting.current < WAIT_MS) missed.current = true;
    else await read();
  }, [read]);

  useEffect(() => {
    alive.current = true;
    if (site) void load();
    return () => {
      alive.current = false;
    };
  }, [load, site]);

  useEffect(() => {
    if (!site) return;
    return onSetupChanged("invite", () => void load());
  }, [load, site]);

  // Клиент подтвердил Яндекс по ссылке, пока экран открыт: /api/me уже новый, карточка перечитывает и себя.
  const yandexNow = connectionMark(me);
  const yandexSeen = useRef(yandexNow);
  useEffect(() => {
    if (yandexSeen.current === yandexNow) return;
    yandexSeen.current = yandexNow;
    void load();
  }, [load, yandexNow]);

  const data = view.status === "ready" ? view.data : null;
  // Строки Метрики и Вебмастера выше говорят то же, что карточка: один ответ на экран (Issue #1206).
  const tell = useRef(onState);
  tell.current = onState;
  const step = view.status;
  useEffect(() => tell.current?.(step === "ready" ? { status: "ready", data } : { status: step }), [step, data]);
  // Переход из «Моих сайтов» (#site-setup): карточка появляется после ответа сервера, тогда к ней и подводим, один раз.
  const { hash, key } = useLocation();
  const card = useRef<HTMLElement>(null);
  const led = useRef<string | null>(null);
  const shown = data !== null;
  useEffect(() => {
    if (!shown || hash !== "#site-setup" || led.current === key) return;
    led.current = key;
    card.current?.scrollIntoView?.({ block: "start" });
    card.current?.focus();
  }, [shown, hash, key]);
  const pause = data?.busy ? POLL_MS : data && (data.status === "active" || !data.yandex) ? WAIT_MS : null;
  useEffect(() => {
    if (pause === null) return;
    const timer = setInterval(() => document.visibilityState !== "hidden" && void load(), pause);
    return () => clearInterval(timer);
  }, [pause, load]);

  // Сеть вернулась: дочитываем сами, не дожидаясь нажатия.
  useEffect(() => {
    if (saved === null) return;
    const back = () => void load();
    window.addEventListener("online", back);
    return () => window.removeEventListener("online", back);
  }, [saved, load]);

  async function act(fn: () => Promise<SiteSetup | null | undefined>, done?: string, say = setupErrorText): Promise<boolean> {
    setBusy(true);
    setError(null);
    acting.current = Date.now();
    acts.current += 1;
    const from = here.current;
    try {
      const fresh = await fn();
      if (fresh !== undefined && from === here.current) accept(fresh);
      if (done) toast(done);
      return true;
    } catch (e) {
      passing.current = e instanceof ApiRequestError && (e.code === "not_active" || e.code === "rate_limited");
      if (alive.current) setError(say(e));
      if (isSiteChanged(e)) sync();
      await read();
      return false;
    } finally {
      acting.current = 0;
      if (missed.current) {
        missed.current = false;
        void read();
      }
      if (alive.current) setBusy(false);
    }
  }

  if (!site) return null;
  if (view.status === "loading") return null;
  if (view.status === "failed")
    return (
      <section className="card stack" aria-labelledby="ss-title">
        <h2 id="ss-title">Настройка сайта</h2>
        <p className="small muted">Не получилось загрузить ход настройки. Остальные подключения работают.</p>
        <div className="row">
          <button type="button" className="btn sm" onClick={() => void load()}>
            Повторить
          </button>
        </div>
      </section>
    );
  if (!data) return null;

  const mark = badge(data);
  const yandex = () => void beginConnect(api, CONNECTIONS_PATH).catch((e) => {
    passing.current = false;
    setError(setupErrorText(e));
  });
  // Запуск поручает настройке и счетчик, и Вебмастер: прежнее «Пропустить» в мастере больше не действует.
  const started = () => {
    setSkipped(me.client.id, "metrika", false);
    setSkipped(me.client.id, "webmaster", false);
    setupChanged("setup");
  };
  const start = (add: string[]) => void act(() => api.startSiteSetup(data.offer.version, startActions(data, add)), "Начали: работаем дальше сами").then((ok) => ok && started());
  // Согласие и доступ одним нажатием: настройка запущена и продолжится сама, когда Яндекс вернет доступ.
  const connectAndStart = (add: string[]) => void act(() => api.startSiteSetup(data.offer.version, startActions(data, add))).then((ok) => ok && (started(), yandex()));
  const check = (closed?: number) => void act(() => api.checkSiteSetup(closed));
  // Сбой чтения после записи не ошибка записи: undefined значит «свежего ответа нет», карточка остается прежней.
  const reread = () => api.getSiteSetup().catch(() => undefined);
  const choose = (id: string) =>
    void act(async () => {
      const s = me.site!;
      // выбранный сайт Вебмастера не передаем: сервер его сохранит
      await api.saveSite({ url: s.url, engine: s.engine, metrika_counter_id: id, expected: expectedButHost(s) });
      if (alive.current) setWritten({ place, id });
      toast("Счетчик выбран");
      sync(); // остальные карточки отправляют номер из /api/me: старый стер бы новый
      return reread();
    }, undefined, (e) => (isSiteChanged(e) ? errorText(e) : setupErrorText(e)));
  const lock = busy || data.busy || !owner;
  // Все сделано и ничего не ждет человека: одна строка, ход и журнал по нажатию. Сбой раскрывает ту же карточку,
  // а не рисует ее заново: открытый журнал и место на экране не теряются.
  const calm = data.status === "done" && STEPS.every((x) => data.steps[x.id]) && data.needs.length === 0 && !missingConsent(data).length
    && !data.held;
  const head = (
    <>
      <h2 id="ss-title">Настройка сайта</h2>
      <Badge tone={mark.tone}>{mark.label}</Badge>
    </>
  );
  const body = (
    <>
      {error && <Banner kind="crit">{error}</Banner>}
      {saved !== null && !busy && (
        <Banner kind="warn">
          Счетчик № {saved} выбран и сохранен. Обновить карточку не получилось, выбирать заново не нужно.{" "}
          <button type="button" className="btn sm" onClick={() => void act(reread)}>
            Обновить
          </button>
        </Banner>
      )}
      {stale && saved === null && !busy && (
        <Banner kind="warn">
          Не получилось обновить карточку: сведения ниже могли устареть.{" "}
          <button type="button" className="btn sm" onClick={() => void load()}>
            Повторить
          </button>
        </Banner>
      )}
      <ol className="list cx-list ss-steps" aria-label="Ход настройки">
        {STEPS.map((step) => {
          const done = data.steps[step.id];
          const note = stepNote(data, step);
          return (
            <li key={step.id} className={`cx-row${note ? "" : " cx-short"}`}>
              <span className={`cx-ico${done ? " ok" : ""}`} aria-hidden="true">
                {done ? "✓" : ""}
              </span>
              <span className="cx-name">{step.title}</span>
              {note && <span className="cx-note">{note}</span>}
              <span className={`badge ${done ? "ok" : ""}`}>{done ? "Сделано" : "Еще нет"}</span>
            </li>
          );
        })}
      </ol>
      <details>
        <summary className="small">Что значат эти слова</summary>
        <ul className="small" style={{ margin: "8px 0 0", paddingLeft: 18 }}>
          {WORDS.map(([word, text]) => (
            <li key={word}>
              <b>{word}</b>: {text}.
            </li>
          ))}
        </ul>
      </details>
      {data.held ? (
        <Banner kind="info">Обслуживание сайта остановлено, поэтому сейчас мы ничего на нем не меняем.</Banner>
      ) : data.status === "off" ? (
        <StartBlock key={offerMark(data)} quiet={quiet} data={data} owner={owner} lock={lock} onYandex={connectAndStart} onStart={start} />
      ) : data.status === "expired" ? (
        <div className="stack">
          <p>За 30 дней настройка не завершилась, и мы перестали проверять сайт. Нажмите «Продолжить», когда будете готовы.</p>
          {data.blog_counter && <p>{blogLag(data)}</p>}
          {consentStale(data) && <Consent title="Список действий изменился. Нажимая «Продолжить», вы разрешаете нам:" list={common(data)} />}
          <div className="row">
            <button type="button" className={quiet ? "btn" : "btn primary"} disabled={lock} onClick={() => start(consentStale(data) ? common(data).map((a) => a.code) : [])}>
              Продолжить
            </button>
          </div>
        </div>
      ) : (
        <Active key={place} quiet={quiet} saved={saved !== null} data={data} plugin={api.sitePluginUrl()} lock={lock} onYandex={yandex} onStart={start} onCheck={check} onChoose={choose} />
      )}
      {!owner && <p className="small muted">Запускает и отменяет настройку владелец проекта.</p>}
      <Journal rows={data.journal} lock={lock || data.held} onUndo={(id) => void act(() => api.undoSiteSetup(id), "Отменяем изменение")} />
      {data.status === "active" && (
        <div className="row small" style={{ justifyContent: "space-between" }}>
          <span className="muted">
            {data.checked_at ? `Последняя проверка ${fmtDate(data.checked_at)}. ` : ""}Проверяем сами{data.deadline_at ? ` до ${fmtDate(data.deadline_at)}` : ""}.
          </span>
          {owner && (
            <button type="button" className="btn sm ghost" disabled={lock} onClick={() => void act(() => api.stopSiteSetup(), "Настройка остановлена").then((ok) => ok && setupChanged("setup"))}>
              Остановить
            </button>
          )}
        </div>
      )}
    </>
  );
  return (
    <section className="card stack" aria-labelledby="ss-title" data-site-setup={data.status} ref={card} id="site-setup" tabIndex={-1}>
      {calm ? (
        <details className="ss-done" open={opened || !!error || stale} onToggle={(e) => setOpened(e.currentTarget.open)}>
          <summary>{head}</summary>
          <div className="stack">{body}</div>
        </details>
      ) : (
        <>
          <div className="panel-title">{head}</div>
          {body}
        </>
      )}
    </section>
  );
}

/** Пояснение только у текущего шага: у сделанного хватает галочки, до следующих очередь не дошла (№1206, замечание 20). */
function stepNote(data: SiteSetup, step: (typeof STEPS)[number]): string | null {
  if (data.steps[step.id]) return null;
  if (step.id === "data" && !data.yandex && (data.status === "done" || data.status === "active")) return "без доступа к Яндексу мы их не получаем";
  return data.status !== "done" && STEPS.find((x) => !data.steps[x.id])?.id === step.id ? step.wait : null;
}

/** Показанный список: кнопка рядом отправляет ровно его. */
export function Consent({ title, list }: { title: string; list: SiteSetupAction[] }) {
  if (!list.length) return null;
  return (
    <div className="stack small" style={{ gap: 6 }}>
      <b>{title}</b>
      <ul style={{ margin: 0, paddingLeft: 18 }}>
        {list.map((a) => (
          <li key={a.code}>{withContact(a.text)}</li>
        ))}
      </ul>
    </div>
  );
}

/** Согласие дано этому тексту: сменилась версия или список, отметка и открытый вопрос сбрасываются. */
const offerMark = (s: SiteSetup) => JSON.stringify([s.site, s.offer.version, s.offer.actions.map((a) => [a.code, a.text])]);

/** До запуска: что именно сделаем и на что человек соглашается. Запрос в репозиторий отмечается отдельно. */
function StartBlock({ quiet, data, owner, lock, onYandex, onStart }: { quiet: boolean; data: SiteSetup; owner: boolean; lock: boolean; onYandex: (add: string[]) => void; onStart: (add: string[]) => void }) {
  const team = useTeam();
  const [repo, setRepo] = useState(false);
  const [asking, setAsking] = useState(false); // список согласия открывает кнопка: такой же уже стоит у «Запросить доступы»
  const separate = data.offer.actions.find((a) => a.code === INSTALL_REPO);
  const list = common(data);
  return (
    <div className="stack">
      <p>После запуска работаем сами. Если понадобитесь вы, скажем, что сделать.</p>
      {data.blog_counter && <p>{blogLag(data)}</p>}
      {!data.yandex ? (
        <>
          <p className="small muted">{team ? "Если сайт не ваш, создайте для клиента ссылку в карточке «Запросить доступы у клиента»" : "Если счетчик и сайт на аккаунте другого человека, отправьте ему ссылку с этого экрана"}: вместе с ней начнется и настройка.</p>
          {owner && !asking && (
            <div className="row">
              <button type="button" className="btn" disabled={lock} onClick={() => (list.length ? setAsking(true) : onYandex([]))}>
                Подключить Яндекс и настроить сайт
              </button>
            </div>
          )}
          {owner && asking && (
            <div className="stack" role="group" aria-label="Согласие на настройку">
              <Consent title="Нажимая «Разрешить и перейти в Яндекс», вы разрешаете нам:" list={list} />
              <div className="row">
                <button type="button" className={quiet ? "btn" : "btn primary"} disabled={lock} onClick={() => onYandex(list.map((a) => a.code))}>
                  Разрешить и перейти в Яндекс
                </button>
                <button type="button" className="btn ghost" disabled={lock} onClick={() => setAsking(false)}>
                  Отмена
                </button>
              </div>
            </div>
          )}
        </>
      ) : (
        <>
          <Consent title="Нажимая «Настроить сайт», вы разрешаете нам:" list={list} />
          {separate && owner && (
            <label className="row small" style={{ alignItems: "flex-start", flexWrap: "nowrap" }}>
              <input type="checkbox" checked={repo} onChange={(e) => setRepo(e.target.checked)} />
              <span>{withContact(separate.text)}</span>
            </label>
          )}
          {owner && (
            <div className="row">
              <button type="button" className={quiet ? "btn" : "btn primary"} disabled={lock} onClick={() => onStart([...list.map((a) => a.code), ...(repo ? [INSTALL_REPO] : [])])}>
                Настроить сайт
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function Active({ quiet, data, saved, plugin, lock, onYandex, onStart, onCheck, onChoose }: { quiet: boolean; data: SiteSetup; saved: boolean; plugin: string; lock: boolean; onYandex: () => void; onStart: (add: string[]) => void; onCheck: (closed?: number) => void; onChoose: (id: string) => void }) {
  const needs = data.needs.map((n) => ({ need: n, text: needText(n, data) }));
  // Главная кнопка одна: у первой причины, где человек может что-то сделать; остальные причины строками ниже.
  const main = needs.find((x) => x.text.act !== null) ?? needs[0];
  const rest = needs.filter((x) => x !== main);
  const stale = consentStale(data); // сначала согласие на новый текст (список ниже), затем кнопки с отдельным действием
  const [chosen, setChosen] = useState<string | null>(null);
  const blue = quiet ? "btn" : "btn primary";
  const a = main?.text.act ?? null;
  // действие главной кнопки второй раз ниже не предлагаем, кроме нового текста согласия: там список показываем целиком
  const extra = missingConsent(data).filter((x) => stale || !(a?.kind === "start" && a.add === x.code));
  // Отмеченного счетчика в новой выдаче нет: выбор снят, а не спрятан.
  const gone = chosen !== null && !(a?.kind === "choose" && main?.need.counters.some((c) => c.id === chosen));
  useEffect(() => {
    if (gone) setChosen(null);
  }, [gone]);
  // список пуст, а действие кнопки отдельное: согласие на него это сама кнопка, прятать ее нельзя, иначе тупик
  const startable = a?.kind === "start" && (!stale || (extra.length === 0 && Boolean(a.add)));
  return (
    <div className="stack">
      {data.busy && <p role="status">Работаем с сайтом. Страница обновится сама.</p>}
      {data.status === "done" && !main && <p>Все готово: счетчик работает, данные о посещениях идут. Дальше мы собираем их сами.</p>}
      {data.status === "active" && !main && !data.busy && <p>{extra.length > 0 ? "Сайт проверяем сами. От вас нужно только разрешение ниже." : "Сейчас от вас ничего не нужно. Мы проверяем сайт сами и напишем здесь, если понадобится ваш шаг."}</p>}
      {main && (
        <div className="stack ss-need" data-need={main.need.code}>
          <h3>{main.text.title}</h3>
          <p>{withContact(main.text.text)}</p>
          {main.text.plugin && (
            <ol className="small" style={{ margin: 0, paddingLeft: 18 }}>
              {pluginSteps(main.need.connected).map((x) => (
                <li key={x}>{x}</li>
              ))}
            </ol>
          )}
          {main.text.fields && <PluginFields data={data} />}
          {a?.kind === "choose" && !saved && (
            <fieldset className="stack" style={{ gap: 6, border: 0, padding: 0, margin: 0 }}>
              <legend className="sr-only">Счетчики в подключенном аккаунте</legend>
              {main.need.counters.map((c) => (
                <label key={c.id} className="row small">
                  <input type="radio" name="ss-counter" value={c.id} checked={chosen === c.id} onChange={() => setChosen(c.id)} /> № {c.id}, {c.name || "без названия"}
                  {c.site ? `, ${c.site}` : ""}
                </label>
              ))}
            </fieldset>
          )}
          {main.text.code &&
            (a?.kind === "check" ? (
              <CodeBlock data={data} />
            ) : (
              <details>
                <summary>{main.text.plugin ? "Поставить код без плагина" : "Вставить код самому"}</summary>
                <div className="stack" style={{ marginTop: 8 }}>
                  <CodeBlock data={data} />
                </div>
              </details>
            ))}
          <div className="row">
            {a?.kind === "yandex" && (
              <button type="button" className={blue} disabled={lock} onClick={onYandex}>
                {a.label}
              </button>
            )}
            {a?.kind === "to" && (
              <Link className={blue} to={a.to}>
                {a.label}
              </Link>
            )}
            {a?.kind === "href" && (
              <a className={blue} href={a.href} target="_blank" rel="noopener noreferrer">
                {a.label}
              </a>
            )}
            {a?.kind === "plugin" && (
              <a className={blue} href={plugin}>
                {a.label}
              </a>
            )}
            {a?.kind === "start" && startable && (
              <button type="button" className={blue} disabled={lock} onClick={() => onStart(a.add ? [a.add] : [])}>
                {a.label}
              </button>
            )}
            {a?.kind === "choose" && !saved && (
              <button type="button" className={blue} disabled={lock || !chosen || gone} onClick={() => chosen && onChoose(chosen)}>
                Использовать этот счетчик
              </button>
            )}
            {a?.kind === "closed" && (
              <button type="button" className={blue} disabled={lock} onClick={() => onCheck(a.number)}>
                {a.label}
              </button>
            )}
            {main.text.link && (
              <a className="btn" href={main.text.link.href} target="_blank" rel="noopener noreferrer">
                {main.text.link.label}
              </a>
            )}
            {main.text.closed !== undefined && (
              <button type="button" className="btn" disabled={lock} onClick={() => onCheck(main.text.closed)}>
                Запрос закрыт
              </button>
            )}
            {data.status === "active" && (
              <button type="button" className={`btn ${a?.kind === "check" && !main.text.code ? (quiet ? "" : "primary") : "ghost"}`} disabled={lock} onClick={() => onCheck()}>
                Проверить сейчас
              </button>
            )}
          </div>
        </div>
      )}
      {!main && data.status === "active" && !data.busy && (
        <div className="row">
          <button type="button" className="btn" disabled={lock} onClick={() => onCheck()}>
            Проверить сейчас
          </button>
        </div>
      )}
      {rest.length > 0 && (
        <div className="stack small" style={{ gap: 6 }}>
          <b>Затем</b>
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            {rest.map((x) => (
              <li key={x.need.code}>{x.text.title}</li>
            ))}
          </ul>
        </div>
      )}
      {extra.length > 0 && (
        <div className="stack small" style={{ gap: 6 }} data-extra-consent>
          <Consent title={stale ? "Список действий изменился. Нажимая «Разрешить», вы разрешаете нам:" : "Можем сделать еще, если разрешите"} list={extra} />
          {data.values.counter_id && !data.blog_counter && extra.some((x) => x.code === INSTALL_BLOG) && <p>Пока счетчика на блоге нет, посещения статей не считаются.</p>}
          <div className="row">
            <button type="button" className={main ? "btn sm" : blue} disabled={lock} onClick={() => onStart(extra.map((x) => x.code))}>
              Разрешить
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

/** Значения для полей плагина: номер счетчика и код подтверждения без тега. */
function PluginFields({ data }: { data: SiteSetup }) {
  const { rows, keep } = pluginValues(data);
  if (rows.length === 0) return null;
  return (
    <>
    {keep && <p className="small">Номер счетчика вписывать не нужно: счетчик на сайте уже есть. Поле с номером оставьте как есть.</p>}
    <ul className="stack small" style={{ gap: 6, margin: 0, padding: 0, listStyle: "none" }}>
      {rows.map(([title, value]) => (
        <li key={title} className="row">
          <span style={{ overflowWrap: "anywhere" }}>
            {title}: <b className="mono">{value}</b>
          </span>
          <CopyButton value={value} what={title.toLowerCase()} />
        </li>
      ))}
    </ul>
    </>
  );
}

/** Готовый код, шаги под движок сайта и задание тому, кто ведет сайт. */
function CodeBlock({ data }: { data: SiteSetup }) {
  const code = snippet(data);
  const task = developerTask(data);
  if (!code || !task) return null;
  return (
    <>
      <CopyForAi text={task}>Скопируйте задание с готовым кодом и отправьте в чат с ИИ или тому, кто ведет ваш сайт. Паролей в нем нет.</CopyForAi>
      <details>
        <summary>Вставить код самому</summary>
        <div className="stack" style={{ marginTop: 8 }}>
          <ol className="small" style={{ margin: 0, paddingLeft: 18 }}>
            {codeSteps(data.channel).map((x) => (
              <li key={x}>{x}</li>
            ))}
          </ol>
          <pre className="ai-task-text mono small">{code}</pre>
          <div className="row">
            <CopyButton value={code} what="код для сайта" />
            {data.values.counter_id && <span className="small muted">Номер счетчика: {data.values.counter_id}</span>}
          </div>
        </div>
      </details>
    </>
  );
}

function Journal({ rows, lock, onUndo }: { rows: SiteSetupOp[]; lock: boolean; onUndo: (id: string) => void }) {
  const [asking, setAsking] = useState<string | null>(null);
  if (rows.length === 0) return null;
  return (
    <details>
      <summary>Журнал изменений ({rows.length})</summary>
      <ul className="ss-journal">
        {rows.map((op) => {
          const v = opView(op);
          return (
            <li key={op.id} data-op={op.action}>
              <div className="row" style={{ justifyContent: "space-between" }}>
                <span>
                  {v.title}
                  {op.resource && op.action === "counter_create" ? ` № ${op.resource}` : ""}, <span className="muted small">{fmtDate(op.at)}</span>
                </span>
                <Badge tone={v.tone}>{v.label}</Badge>
              </div>
              {v.note && <p className="small muted">{v.note}</p>}
              <div className="row small">
                {op.url && (
                  <a href={op.url} target="_blank" rel="noopener noreferrer">
                    Открыть запрос
                  </a>
                )}
                {op.can_undo && asking !== op.id && (
                  <button type="button" className="btn sm ghost" disabled={lock} onClick={() => setAsking(op.id)}>
                    Отменить изменение
                  </button>
                )}
              </div>
              {op.can_undo && asking === op.id && (
                <div className="stack small" role="group" aria-label="Подтверждение отмены">
                  <span>Уберем с сайта то, что поставили, и остановим настройку. Счетчик и сайт в Вебмастере останутся в вашем аккаунте.</span>
                  <div className="row">
                    <button
                      type="button"
                      className="btn sm"
                      disabled={lock}
                      onClick={() => {
                        setAsking(null);
                        onUndo(op.id);
                      }}
                    >
                      Да, отменить
                    </button>
                    <button type="button" className="btn sm ghost" onClick={() => setAsking(null)}>
                      Оставить
                    </button>
                  </div>
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </details>
  );
}
