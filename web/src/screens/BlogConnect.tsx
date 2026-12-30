import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import type { Engine, PublishConnection, PublishHandoff, SiteProbe } from "../api/types";
import { useMe, useSession } from "../auth/session";
import { AUTO_LABEL, autoAvailable, bestMethod, blogAddress, blogBlocked, checkNote, connectContext, effectiveEngine, engineSource, engineUnknown, formatNeedsYou, hasAutoConnect, leadText, primaryAction, statusView, type StatusView, type Tone, viaWordpress, wordpressWaits, wordpressWaitsView } from "../blogConnect";
import { placeHint } from "../blogPlace";
import { agentConnectPrompt, developerSpec, HANDOFF_NO_LINK, handoffLink, selfSteps } from "../connectPrompts";
import { githubChoosePending } from "../connectReturn";
import { loadProbe } from "../loadProbe";
import { errorText } from "../errors";
import { expectedEngine } from "../expectedSite";
import { platformOf } from "../found";
import { ENGINE_LABEL } from "../guides";
import { hasSection, isOwner, isSeat, readOnly } from "../roles";
import { Badge, toast, type Tone as BadgeTone } from "../ui/kit";
import { BlogCard } from "./BlogCard";
import { BlogPlaceQuestion } from "./BlogPlace";
import { RepoAccess } from "./RepoAccess";
import { WordPressAccess, type WordPressSaid } from "./WordPressAccess";
import { WordPressSection } from "./WordPressSection";
import { withContact } from "../ui/contact";

type Panel = "auto" | "agent" | "developer" | null;

/** Движки на выбор, когда наш не определил (поручение владельца 18.12.2026, пункт 3): от ответа зависит способ. */
const CHOOSE: Engine[] = ["static", "wordpress", "tilda", "bitrix", "other"];

/** «На чем сделан сайт?»: одно нажатие сохраняет движок у сайта, дальше его используют все шаги и задание помощнику. */
function EngineChooser({ busy, current, onPick, onUnsure }: { busy: boolean; current: Engine | null; onPick: (e: Engine) => void; onUnsure?: () => void }) {
  return (
    <div className="stack" style={{ gap: 8 }} data-engine-chooser>
      <b className="small">На чем сделан сайт?</b>
      <div className="row" style={{ flexWrap: "wrap" }}>
        {CHOOSE.map((e) => (
          <button key={e} type="button" className={e === current ? "btn primary sm" : "btn sm"} aria-pressed={e === current} disabled={busy} onClick={() => onPick(e)}>
            {ENGINE_LABEL[e]}
          </button>
        ))}
        {onUnsure && (
          <button type="button" className="btn sm" disabled={busy} onClick={onUnsure}>
            {ENGINE_LABEL.unknown}
          </button>
        )}
      </div>
    </div>
  );
}

/** Копирование не удалось: отметку «передано» клиент ставит сам, когда отправил текст. */
function SentButton({ busy, onClick }: { busy: boolean; onClick: () => void }) {
  return (
    <div className="row">
      <button type="button" className="btn sm" disabled={busy} onClick={onClick} data-handoff-sent>
        Текст отправлен
      </button>
    </div>
  );
}

const BADGE: Record<Tone, BadgeTone | undefined> = { ok: "ok", info: "accent", warn: "warn", crit: "crit", neutral: undefined };

/** Блог подключает сотрудник: клиента, чей сайт он ведет, действовать не просим. */
const SEAT_VIEW: StatusView = { tone: "neutral", title: "Настраивает менеджер", text: "Блог подключает и настраивает ваш менеджер Echo AI, от вас ничего не нужно." };

/** Состояние одной строкой: его показывает и свернутая строка «Настроек». */
export interface BlogStatus {
  title: string;
  tone: BadgeTone | undefined;
}

async function copy(text: string, ok: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    toast(ok);
    return true;
  } catch {
    toast("Не удалось скопировать: текст открыт ниже, выделите его вручную");
    return false;
  }
}

/**
 * «Подключение блога» (поручение владельца 18.12.2026, docs/CONNECT-BLOG.md): адрес блога, статус одной строкой, четыре
 * действия и «Проверить подключение»; все остальное свернуто в «Другие способы и настройки». Один экран для мастера
 * (шаг «Блог») и «Настроек». Статус берется только с сервера (/api/publish-connection): сохраненный адрес блога успехом
 * не считается. Задание ИИ-агенту и ТЗ разработчику собирает connectPrompts.ts (одноразовое подключение, без паролей).
 * onLater: что делать после «Подключить позже» (в мастере: следующий шаг).
 */
export function BlogConnect({ onLater, onStatus }: { onLater?: () => void; onStatus?: (status: BlogStatus | null) => void }) {
  const api = useApi();
  const me = useMe();
  const { refresh, refreshQuiet } = useSession();
  const [params] = useSearchParams();
  const owner = isOwner(me);
  const site = me.site;
  const [probe, setProbe] = useState<SiteProbe | null>(null);
  const [looking, setLooking] = useState(false);
  const siteNow = useRef(site);
  siteNow.current = site;
  const siteUrl = site?.url;
  const canProbe = owner && !me.support;
  // Статус помним вместе с тем, к чему он относится: адрес, движок или место статей сменились, и прежнее «Подключено» не
  // показываем, даже если новый запрос не удался (№1206). Открытая панель при этом остается.
  const scope = JSON.stringify([site?.url, site?.engine, site?.blog_place, site?.blog_url]);
  const scopeNow = useRef(scope);
  scopeNow.current = scope;
  const [got, setGot] = useState<{ of: string; pc: PublishConnection } | null>(null);
  const pc = got?.of === scope ? got.pc : null;
  const asked = useRef(0); // номер последнего начатого запроса о статусе
  /** Зовут до запроса: действует ответ того, что начато последним и о нынешнем состоянии сайта. false: ответ уже не нужен. */
  const answer = () => {
    const mine = ++asked.current;
    return (r: PublishConnection): boolean => {
      if (mine !== asked.current || scopeNow.current !== scope) return false;
      setGot({ of: scope, pc: r });
      return true;
    };
  };
  const [loadError, setLoadError] = useState<string | null>(null);
  const [panel, setPanel] = useState<Panel>(null);
  const [copied, setCopied] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [cardKey, setCardKey] = useState(0);
  const [unsure, setUnsure] = useState<string | null>(null); // для какого сайта ответили «Не знаю»
  const wpSaid = useRef<WordPressSaid>({});

  const load = useCallback(() => {
    let alive = true;
    const of = scopeNow.current;
    const mine = ++asked.current;
    const actual = () => alive && mine === asked.current;
    api.getPublishConnection().then(
      (r) => actual() && scopeNow.current === of && (setGot({ of, pc: r }), setLoadError(null)),
      (e) => actual() && setLoadError(errorText(e)),
    );
    return () => {
      alive = false;
    };
  }, [api]);

  useEffect(() => {
    let alive = true;
    void loadProbe(api, siteNow.current, canProbe, (p) => alive && setProbe(p), (on) => alive && setLooking(on));
    return () => {
      alive = false;
    };
  }, [api, siteUrl, canProbe]);

  // статус перечитываем при каждой смене данных сайта (сохранили ответ, доступ, движок)
  useEffect(load, [load, me.site]);

  const tildaReady = got?.pc.tilda_ready === true; // готовность нашей публикации в Тильду от места статей не зависит
  const toWordpress = viaWordpress(pc);
  const best = bestMethod(site ?? null, probe, tildaReady, toWordpress);
  // «Не знаю, на чем сайт»: блог на поддомене от движка не зависит. Движок не выдумываем и не сохраняем.
  const canSubdomain = Boolean(site) && site!.blog_place !== "path" && platformOf(site!.url) === null && engineUnknown(effectiveEngine(site ?? null, probe)) && !hasAutoConnect(best);
  const method = canSubdomain && unsure === site!.url ? "subdomain" : best;
  // возврат с GitHub или WordPress: блок способа сразу открыт, иначе выбор репозитория или итог спрятаны
  useEffect(() => {
    if ((method === "github_app" && githubChoosePending()) || (method === "wordpress" && params.get("wordpress"))) setPanel("auto");
  }, [method, params]);
  // Блог на поддомене начат, а записи домена еще нет: запись видна сразу, а не в свернутом разделе, и «Подключить блог на
  // поддомене» не предлагаем заново (Issue #1778: «Продолжить» и «Показать запись» открывают запись).
  const dnsWaits = method === "subdomain" && pc?.fix === "dns_pending";
  // Ответ о месте статей сменили: открытое этим эффектом закрываем, иначе на виду остается способ, который не выбирали.
  const openedForDns = useRef(false);
  const place = site?.blog_place ?? null;
  useEffect(() => {
    if (!openedForDns.current || place === "subdomain") return;
    openedForDns.current = false;
    setPanel(null);
  }, [place]);
  useEffect(() => {
    if (!dnsWaits) return;
    openedForDns.current = true;
    setPanel("auto");
  }, [dnsWaits]);

  const wpWaits = wordpressWaits(site ?? null, pc);
  const ready = pc?.state === "connected" || (pc?.state === "team_pending" && !formatNeedsYou(pc));
  const shown = isSeat(me) && pc && !ready ? SEAT_VIEW : site && pc ? wpWaits && pc.state === "connected" ? wordpressWaitsView(pc) : statusView(pc, Date.now(), effectiveEngine(site, probe), platformOf(site.url)) : null;
  const shownTitle = shown?.title ?? (loadError ? "Нет данных" : null);
  const shownTone = shown ? BADGE[shown.tone] : undefined;
  useEffect(() => onStatus?.(shownTitle ? { title: shownTitle, tone: shownTone } : null), [onStatus, shownTitle, shownTone]);

  if (!site) return null;

  const addr = blogAddress(site, probe);
  const ctx = connectContext(site, probe, window.location.origin, tildaReady, toWordpress);
  const devLink = handoffLink(window.location.origin, ctx, "dev");
  const engine = effectiveEngine(site, probe);
  const view = shown;
  // домен подтвержден, а блог не откроется: подключать заново нечего, помеху и запись домена показывает карточка блога
  const blocked = blogBlocked(pc);
  const connected = pc?.state === "connected" || pc?.state === "team_pending" || blocked;
  // формат подтверждает сотрудник с разделом «Клиенты», а не безымянные «мы»
  const confirmsFormat = pc?.reason === "format_pending" && pc.state === "team_pending" && !formatNeedsYou(pc) && !readOnly(me) && hasSection(me, "clients");
  // Блок WordPress на экране один: в панели способа, сразу под статусом или в свернутом разделе. Где ему быть, решает
  // статус, а сказанное блоком (wpSaid) переезжает вместе с ним.
  const wpInPanel = panel === "auto" && method === "wordpress";
  const cardInPanel = panel === "auto" && method === "subdomain";
  // блог начали и не подтвердили, а статьи уже идут на сам сайт: остается только выключить его
  const leftover = toWordpress && pc?.blog_host === null && site.blog_place !== "path";
  const platform = platformOf(site.url);
  const primary = primaryAction(method, engine, platform);
  // своего домена нет, а в Тильду публиковать нечем: помощнику передавать тоже нечего
  const helpers = !(primary === "later" && engine === "tilda");
  const autoLabel = method === "github_app" || method === "wordpress" || method === "subdomain" || method === "tilda" ? AUTO_LABEL[method] : null;

  async function run(key: string, fn: () => Promise<void>) {
    setBusy(key);
    setError(null);
    setNote(null);
    try {
      await fn();
    } catch (e) {
      setError(errorText(e));
      // часть могла сохраниться до сбоя: по прежним данным повтор получил бы отказ «данные изменились»
      void refreshQuiet().catch(() => undefined);
    } finally {
      setBusy(null);
    }
  }

  const handoff = async (mode: PublishHandoff) => {
    const show = answer();
    show(await api.setPublishHandoff(mode));
  };

  // главная кнопка способа: найденный пробой раздел и распознанный движок сохраняем сами (нажатие и есть согласие клиента)
  const auto = () =>
    run("auto", async () => {
      const cur = me.site!;
      const engine = effectiveEngine(cur, probe);
      const hint = placeHint(probe, cur.url);
      let changed = false;
      if (method === "github_app" && engine === "static" && cur.engine !== "static") {
        await api.saveSite({ url: cur.url, engine: "static", expected: expectedEngine(cur) });
        changed = true;
      }
      if ((method === "github_app" || method === "wordpress" || method === "tilda") && !cur.blog_place && hint?.place === "path" && hint.url) {
        await api.saveBlogPlace("path", hint.url);
        changed = true;
      }
      // Поддомен: здесь только открываем шаг. Ответ «на поддомене» сохранится вместе с блогом кнопкой «Подключить блог» (№1206).
      // На адресе платформы прежний ответ «на поддомене» или «блога нет» невыполним и не дал бы подключить GitHub или Тильду.
      if ((method === "github_app" || method === "tilda") && (cur.blog_place === "subdomain" || cur.blog_place === "none")) {
        if (hint?.place === "path" && hint.url) await api.saveBlogPlace("path", hint.url);
        else await api.saveBlogPlace(null);
        changed = true;
      }
      if (changed) await refresh();
      setPanel("auto");
    });

  // выбор клиента сохраняется у сайта сразу: шаг «Сайт», этот экран и задание помощнику берут его, проба его не перекрывает
  const pickEngine = (e: Engine) =>
    run("engine", async () => {
      const cur = me.site!;
      if (cur.engine !== e) {
        await api.saveSite({ url: cur.url, engine: e, expected: expectedEngine(cur) });
        await refresh();
      }
      setPanel(null);
      toast(`Сохранено: ${ENGINE_LABEL[e]}`);
    });

  const toAgent = () =>
    run("agent", async () => {
      setPanel("agent");
      // отметку «передано» ставим, только когда текст у клиента: иначе статус ждал бы агента, которому ничего не ушло
      const ok = await copy(agentConnectPrompt(ctx), "Задание скопировано: вставьте его в чат с вашим ИИ-агентом");
      setCopied(ok);
      if (ok) await handoff("agent");
    });

  const toDeveloper = () =>
    run("developer", async () => {
      setPanel("developer");
      const ok = await copy(developerSpec(ctx), "Инструкция скопирована: отправьте ее разработчику");
      setCopied(ok);
      if (ok) await handoff("developer");
    });

  const later = () =>
    run("later", async () => {
      await handoff("later");
      setPanel(null);
      if (onLater) onLater();
      else toast("Хорошо, подключить можно в любой момент здесь же");
    });

  const wordpressChanged = () => {
    void load();
    setCardKey((n) => n + 1); // раздел для статей читает список разделов заново
  };

  const check = () =>
    run("check", async () => {
      const show = answer();
      const r = await api.checkPublishConnection();
      const fresh = show(r);
      // проверка не выполнилась или сорвалась: говорим это, а не «проверили»
      setNote(fresh || r.check.error || r.check.problem ? checkNote(r) : `${r.check.ran ? "Проверили только что. " : ""}Данные за это время изменились, свежий статус выше.`);
      if (site?.engine === "unknown" && r.kind === "wordpress") void refreshQuiet().catch(() => undefined); // движок узнала проверка
      setCardKey((n) => n + 1); // карточка блога читает помеху сама: после проверки прежний ответ устарел
    });

  return (
    <section className="card stack" aria-labelledby="blog-connect-h" data-blog-connect={pc?.state ?? "loading"}>
      <div className="panel-title">
        <h2 id="blog-connect-h">Подключение блога</h2>
        {view && <Badge tone={BADGE[view.tone]}>{view.title}</Badge>}
      </div>
      {addr ? (
        <p style={{ margin: 0, overflowWrap: "anywhere", fontWeight: 600 }} data-blog-address>
          {addr.url}
        </p>
      ) : (
        <p className="small muted" style={{ margin: 0, overflowWrap: "anywhere" }}>
          Сайт: {site.url}
        </p>
      )}
      {loadError && <p className="error-text" role="alert" style={{ margin: 0 }}>{withContact(loadError)}</p>}
      {confirmsFormat ? (
        <p style={{ margin: 0 }} data-status-text>
          Доступ к репозиторию есть. Статьи пойдут, когда вы подтвердите их формат: <Link to={`/admin/clients/${encodeURIComponent(me.client.id)}`}>карточка клиента</Link>, «Техническое», «Формат статьи».
        </p>
      ) : view && view.text && <p style={{ margin: 0 }} data-status-text>{withContact(view.text)}</p>}
      {!connected && !isSeat(me) && pc && pc.state !== "developer_pending" && (pc.state !== "manual" || primary === "later") && <p className="muted" style={{ margin: 0 }}>{leadText(method, Boolean(addr?.found), engine, platform)}</p>}

      {owner && !connected && panel === "auto" && (
        <p style={{ margin: 0 }}>
          <button type="button" className="btn ghost sm" onClick={() => setPanel(null)}>
            Выбрать другой способ
          </button>
        </p>
      )}
      {looking && !connected && primary === "engine" && <p className="small muted" role="status" style={{ margin: 0 }}>Смотрим, на чем сделан сайт: до полуминуты. Если знаете, выберите сами.</p>}
      {owner && !connected && panel !== "auto" && primary === "engine" && <EngineChooser busy={busy !== null} current={null} onPick={(e) => void pickEngine(e)} onUnsure={canSubdomain ? () => { setUnsure(site.url); setPanel("auto"); } : undefined} />}
      {owner && !connected && panel !== "auto" && (
        <div className="row" style={{ flexWrap: "wrap" }} data-blog-actions>
          {primary === "auto" && autoLabel && (
            <button type="button" className="btn primary" disabled={busy !== null} onClick={() => void auto()} data-auto={method}>
              {busy === "auto" ? "Готовим…" : autoLabel}
            </button>
          )}
          {helpers && (
            <>
              <button type="button" className={primary === "agent" ? "btn primary" : "btn"} disabled={busy !== null} onClick={() => void toAgent()}>
                Передать задачу ИИ-агенту
              </button>
              <button type="button" className="btn" disabled={busy !== null} onClick={() => void toDeveloper()}>
                Инструкция для разработчика
              </button>
            </>
          )}
          <button type="button" className={primary === "later" ? "btn primary" : "btn ghost"} disabled={busy !== null} onClick={() => void later()}>
            Подключить позже
          </button>
        </div>
      )}
      {panel === "auto" && <AutoPanel method={method} onChange={load} onWordPress={wordpressChanged} wpSaid={wpSaid} />}
      {panel === "agent" && (
        <div className="ai-task" data-handoff-panel="agent">
          <b>{copied ? "Задание скопировано" : "Скопируйте задание вручную"}</b>
          <span className="small muted">Вставьте его в чат с вашим ИИ-агентом (ChatGPT, Claude, Cursor и др.). Агент сам изучит сайт и подготовит подключение, паролей в задании нет. Когда он закончит, нажмите кнопку подключения, которую он назовет в отчете.</span>
          {!copied && <SentButton busy={busy !== null} onClick={() => run("agent", async () => { await handoff("agent"); setCopied(true); })} />}
          <details open={!copied}>
            <summary className="small">Показать задание</summary>
            <pre className="ai-task-text mono small">{agentConnectPrompt(ctx)}</pre>
          </details>
        </div>
      )}
      {panel === "developer" && (
        <div className="ai-task" data-handoff-panel="developer">
          <b>{copied ? "Инструкция скопирована" : "Скопируйте инструкцию вручную"}</b>
          <span className="small muted">{devLink ? "Отправьте ее разработчику текстом или ссылкой." : HANDOFF_NO_LINK} Паролей в ней нет. Когда он закончит, нажмите кнопку подключения, которую он назовет.</span>
          {!copied && <SentButton busy={busy !== null} onClick={() => run("developer", async () => { await handoff("developer"); setCopied(true); })} />}
          {devLink && (
            <div className="row">
              <button type="button" className="btn sm" onClick={() => void copy(devLink, "Ссылка скопирована: отправьте ее разработчику")}>
                Скопировать ссылку
              </button>
            </div>
          )}
          <details open={!copied}>
            <summary className="small">Показать инструкцию</summary>
            <pre className="ai-task-text mono small">{developerSpec(ctx)}</pre>
          </details>
        </div>
      )}

      {/* в списке это «Доступ к сайту: подключить», поэтому шаги WordPress видны сразу, а не в свернутом разделе */}
      {wpWaits && !wpInPanel && <WordPressAccess said={wpSaid} onChange={wordpressChanged} />}

      {/* проверять есть что, только когда доступ сохранен (пункт 5): иначе кнопки нет, а не ответ «проверять нечего» */}
      {/* пока ждем запись домена, кнопка проверки одна: «Проверить запись» в раскрытой карточке блога */}
      {owner && pc?.checkable && !(cardInPanel && pc.fix === "dns_pending" && pc.state !== "developer_pending") && (
        <div className="row">
          <button type="button" className={connected ? "btn" : "btn ghost"} disabled={busy !== null} onClick={() => void check()}>
            {busy === "check" ? "Проверяем…" : "Проверить подключение"}
          </button>
        </div>
      )}
      {!owner && !isSeat(me) && <p className="small muted" style={{ margin: 0 }}>Подключает блог владелец кабинета.</p>}
      {note && <p className="small" role="status" style={{ margin: 0 }}>{note}</p>}
      {error && <p className="error-text" role="alert" style={{ margin: 0 }}>{withContact(error)}</p>}

      {pc?.kind === "wordpress" && pc.checkable && <WordPressSection key={`section-${cardKey}`} />}

      {blocked && !cardInPanel && <BlogCard key={cardKey} onChange={load} />}

      <details data-blog-more>
        <summary className="small">Другие способы и настройки</summary>
        <div className="stack" style={{ marginTop: 12 }}>
          {owner && !connected && primary !== "engine" && (
            <div className="stack" style={{ gap: 4 }} data-engine-current>
              <span className="small">
                Сайт сделан на: <b>{ENGINE_LABEL[engine ?? "unknown"]}</b>
                {engineSource(site, probe) === "probe" ? " (определили по коду сайта)" : ""}
              </span>
              <EngineChooser busy={busy !== null} current={site.engine === "unknown" ? null : site.engine} onPick={(e) => void pickEngine(e)} />
            </div>
          )}
          {owner && !connected && primary !== "later" && (
            <div className="stack" style={{ gap: 4 }}>
              <b className="small">Как подключить самому</b>
              <ol className="small" style={{ margin: 0, paddingLeft: 20 }}>
                {selfSteps(ctx).map((s) => (
                  <li key={s}>{s}</li>
                ))}
              </ol>
            </div>
          )}
          <BlogPlaceQuestion wordpress={toWordpress} connected={toWordpress ? pc?.state === "connected" : pc?.kind === "blog" && (pc.state === "connected" || blocked)} />
          {(panel !== "auto" || method !== "github_app") && <RepoAccess hideWhenNone={method !== "github_app"} onChange={load} />}
          {!wpWaits && !wpInPanel && site.engine === "wordpress" && <WordPressAccess said={wpSaid} onChange={wordpressChanged} />}
          {site.blog_place === "path" && <BlogCard onlyIfEnabled onChange={load} />}
          {/* на адресе платформы карточка нужна, только чтобы выключить начатый раньше блог */}
          {!blocked && !cardInPanel && (!platform || (pc?.kind === "blog" && pc.checkable)) && (site.blog_place === "subdomain" || site.blog_place === "none") && !leftover && <BlogCard past={toWordpress} onChange={load} />}
          {leftover && <BlogCard onlyIfEnabled past onChange={load} />}
          {pc && !autoAvailable(pc) && (
            <div className="stack" style={{ gap: 4 }} data-manual-publishing>
              <b className="small">Ручная публикация</b>
              <p className="small muted" style={{ margin: 0 }}>
                Пока статьи не выходят сами, утвержденную статью можно поставить на сайт самому: откройте статью, блок «Публикация статьи», и вставьте адрес страницы. Мы сверим, что он на вашем сайте.
              </p>
            </div>
          )}
        </div>
      </details>
    </section>
  );
}

/** Блок главного действия: только выбранный способ. */
function AutoPanel({ method, onChange, onWordPress, wpSaid }: { wpSaid: { current: WordPressSaid }; method: ReturnType<typeof bestMethod>; onChange: () => void; onWordPress: () => void }) {
  if (method === "github_app") return <RepoAccess onChange={onChange} />;
  if (method === "wordpress") return <WordPressAccess said={wpSaid} onChange={onWordPress} />;
  if (method === "subdomain") return <BlogCard onChange={onChange} />;
  if (method === "tilda") return <TildaPanel />;
  return null;
}

/**
 * Тильда: поток блога подключает команда Echo AI после приглашения соавтора (docs/TILDA-PUBLISHER.md). Показывается только при
 * включенной у нас учетной записи (tilda_ready): без нее главный способ Тильды = блог на поддомене (bestMethod, решение 911).
 */
function TildaPanel() {
  const me = useMe();
  // на адресе платформы (*.tilda.ws) своего поддомена нет: такой совет был бы тупиком
  const ownDomain = Boolean(me.site && platformOf(me.site.url) === null);
  return (
    <div className="ai-task" data-tilda-panel="ready">
      <b>Подключить блог Тильды</b>
      <ol className="small" style={{ margin: 0, paddingLeft: 20 }}>
        <li>Проверьте адрес блога выше: из этого раздела статьи будут открываться.</li>
        <li>Пригласите соавтора Echo AI в свой проект Тильды с доступом только к разделу «Потоки»: адрес для приглашения пришлет команда Echo AI.</li>
        <li>Когда мы подключим поток блога, статус здесь сменится сам.</li>
      </ol>
      <p className="small muted" style={{ margin: 0 }}>
        Тильда может взять за это отдельную плату.
        {ownDomain && " Не хотите платить: выберите в «Других способах и настройках» блог на поддомене, его ведем мы и статьи выходят сами."}
      </p>
    </div>
  );
}

/**
 * Одна строка на экране «Статьи» (поручение владельца 18.12.2026): пока блог не подключен, честно говорим, что статьи сами не
 * выйдут, и ведем на экран «Подключение блога». Подключено или настраиваем мы: строки нет. Ошибка загрузки: строки нет
 * (статус не выдумываем).
 */
/** covered: почему статьи не выходят, экран уже сказал сам. */
export function BlogStatusLine({ covered = false }: { covered?: boolean }) {
  const api = useApi();
  const me = useMe();
  const [pc, setPc] = useState<PublishConnection | null>(null);
  useEffect(() => {
    let alive = true;
    api.getPublishConnection().then(
      (r) => alive && setPc(r),
      () => undefined,
    );
    return () => {
      alive = false;
    };
  }, [api, me.site]);
  if (covered || !me.site || !pc || autoAvailable(pc) || (pc.state === "team_pending" && !formatNeedsYou(pc))) return null;
  const view = statusView(pc, Date.now(), me.site.engine, platformOf(me.site.url));
  return (
    <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }} data-blog-status-line={pc.state}>
      <span className="small">
        <Badge tone={BADGE[view.tone]}>{view.title}</Badge>{" "}
        {formatNeedsYou(pc) ? "Доступ есть, но статьи сами пока не выйдут." : pc.fix === "blog_dns" ? "Домен подтвержден, но блог пока не откроется." : pc.state === "connected" ? "Подключение работает, но статьи сами пока не выходят." : "Пока блог не подключен, статьи на сайте сами не выйдут."}
      </span>
      <Link className="btn sm" to="/connect?step=access">
        {formatNeedsYou(pc) ? "Что сделать" : pc.fix === "blog_dns" ? "Что исправить" : pc.state === "connected" ? "Подробнее" : "Подключить блог"}
      </Link>
    </div>
  );
}
