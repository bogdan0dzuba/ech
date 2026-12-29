import { useEffect, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { useMe, useSession } from "../auth/session";
import { clientDecides, decides, isOwner, isSeat, isTeam } from "../roles";
import type { ArticleDecisionBody, ArticleDetail, PageCallInfo, PostDraft } from "../api/types";
import { ApiRequestError } from "../api/types";
import { errorText } from "../errors";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, PageHead, toast, useAsync } from "../ui/kit";
import { articleSiteNote, safePrUrl } from "../repoAccess";
import { articleDateCaption, AUTO_ACCEPT_BADGE, formatPending, manualSection, needsDecision, NUMBERS_WAIT_NOTE, publishBlocked, releaseStatus, releaseStopLink, releaseStopText, serverPending, workBadge, publishBlockLink, publishBlockText } from "../ui/status";
import { ManualPublishing } from "./ManualPublishing";
import { channelTab, editsDrafts, PostPanel } from "./articles/Announcements";
import { ArticleImage } from "./articles/ArticleImage";
import { DraftEdit, SITE_ERROR, useDraftAct } from "./articles/DraftEdit";
import { channelLabel } from "./articles/channelLabel";
import { channelName } from "./articles/ListTools";
import { PostCall } from "./articles/PostCall";
import { drawsPicture, PostPicture } from "./articles/PostPicture";
import { heldArticle } from "./articles/heldArticle";
import { promotionHold } from "./home/PromotionHome";
import { withContact } from "../ui/contact";
import { ScrollTabs } from "../ui/ScrollTabs";

function Body({ a, cover, sign }: { a: ArticleDetail; cover: boolean; sign?: string }) {
  return (
    <div className="article">
      {cover && a.cover && (
        <figure className="article-cover" style={{ margin: "0 0 16px" }}>
          <ArticleImage id={a.id} name={a.cover.name} alt={a.cover.alt} width={a.cover.width} height={a.cover.height} />
          <figcaption className="small">Обложка записи: {a.cover.alt}</figcaption>
        </figure>
      )}
      {a.blocks.map((b, i) => {
        if (b.type === "image") return <figure key={i} style={{ margin: "16px 0" }}><ArticleImage id={a.id} name={b.name} alt={b.alt} width={b.width} height={b.height} /></figure>;
        // Текст показывается как текст: разметки из статьи в страницу не попадает.
        if (b.type === "h2") return <h2 key={i}>{b.text}</h2>;
        if (b.type === "h3") return <h3 key={i}>{b.text}</h3>;
        if (b.type === "table") {
          const head = b.header ? b.rows[0] : null;
          const rest = b.header ? b.rows.slice(1) : b.rows;
          return (
            <div key={i} className="table-wrap" style={{ overflowX: "auto" }}>
              <table className="table">
                {head && (
                  <thead>
                    <tr>{head.map((c, j) => <th key={j} scope="col">{c}</th>)}</tr>
                  </thead>
                )}
                <tbody>
                  {rest.map((r, k) => <tr key={k}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}
                </tbody>
              </table>
            </div>
          );
        }
        if (b.type === "ul") return <ul key={i}>{(Array.isArray(b.text) ? b.text : [b.text]).map((t, j) => <li key={j}>{t}</li>)}</ul>;
        return <p key={i}>{b.text}</p>;
      })}
      {sign && <p className="sign-text" data-sign>{sign}</p>}
    </div>
  );
}

function Decision({ a, offer, onDone, onStale, onHold }: { a: ArticleDetail; offer: boolean; onDone: (a: ArticleDetail) => void; onStale: (message: string) => void; onHold: () => void }) {
  const api = useApi();
  const me = useMe();
  const [mode, setMode] = useState<"idle" | "revision" | "reject">("idle");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [touched, setTouched] = useState(false);

  async function send(d: ArticleDecisionBody, done: string) {
    setBusy(true);
    setError(null);
    try {
      // Решение привязано к версии, которую читал клиент: если текст успел измениться, сервер откажет.
      const next = await api.decideArticle(a.id, { ...d, content_sha256: a.content_sha256 });
      toast(done);
      onDone(next);
    } catch (e) {
      if (e instanceof ApiRequestError && (e.code === "stale_version" || e.code === "version_required")) {
        onStale("Текст изменился, откройте новую версию. Мы загрузили ее: прочитайте и утвердите заново.");
      } else if (e instanceof ApiRequestError && (e.code === "not_decidable" || e.code === "not_in_review" || e.code === "withdrawn")) {
        onStale("Статья уже не ждет решения. Мы обновили данные.");
      } else if (e instanceof ApiRequestError && e.code === "work_unavailable") {
        onHold();
      } else if (e instanceof ApiRequestError && e.code === "owner_only") {
        setError("Решение по статье принимает только владелец кабинета. Попросите его утвердить или отклонить статью.");
      } else setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  const need = comment.trim().length === 0;
  if (!decides(me)) {
    return (
      <section className="card decision" aria-labelledby="dec-h">
        <h2 id="dec-h">Согласование</h2>
        <p className="hint">{clientDecides(me) ? "Статью согласует клиент: он вошел в кабинет. Вам она доступна для чтения." : "Решение по статье принимает только владелец кабинета. Вы можете читать статью, но утвердить или отклонить ее не можете."}</p>
      </section>
    );
  }
  return (
    <section className="card decision" aria-labelledby="dec-h">
      <h2 id="dec-h">{offer ? "Статья не нужна?" : a.auto_accept ? "Не подходит?" : "Ваше решение"}</h2>
      {error && <Banner kind="crit">{error}</Banner>}
      {mode === "idle" && (
        <div className="row">
          {/* статья выйдет сама: утверждать нечего. О новом варианте решают кнопками «Применить» и «Оставить» */}
          {!a.auto_accept && !offer && <button className="btn primary" disabled={busy} onClick={() => void send({ decision: "approve" }, "Статья утверждена")}>
            Утвердить
          </button>}
          {/* текст клиент меняет сам в «Что изменить?»; команде пишет, только если нейросеть недоступна или просьбы кончились */}
          {!(a.site_draft?.can_rewrite && a.site_draft.left > 0) && <button className="btn" disabled={busy} onClick={() => setMode("revision")}>
            Попросить правки
          </button>}
          <button className="btn danger" disabled={busy} onClick={() => setMode("reject")}>
            Отклонить
          </button>
        </div>
      )}
      {mode !== "idle" && (
        <div className="stack">
          <div className="field">
            <label htmlFor="dec-comment">{mode === "revision" ? "Что исправить" : "Почему отклоняете"}</label>
            <textarea id="dec-comment" className={`input ${touched && need ? "invalid" : ""}`} rows={4} maxLength={2000} value={comment} onChange={(e) => setComment(e.target.value)} />
            {touched && need && <span className="error-text" role="alert">Напишите комментарий: без него мы не поймем, что менять.</span>}
          </div>
          <div className="row">
            <button
              className={mode === "reject" ? "btn danger" : "btn primary"}
              disabled={busy}
              onClick={() => {
                setTouched(true);
                if (need) return;
                void send(mode === "revision" ? { decision: "request_revision", comment: comment.trim() } : { decision: "reject", comment: comment.trim() }, mode === "revision" ? "Правки отправлены" : "Статья отклонена");
              }}
            >
              {mode === "revision" ? "Отправить правки" : "Отклонить статью"}
            </button>
            <button className="btn ghost" disabled={busy} onClick={() => { setMode("idle"); setTouched(false); }}>
              Отмена
            </button>
          </div>
        </div>
      )}
      {!offer && (mode === "idle" || a.auto_accept || a.sensitive) && <p className="hint">{a.auto_accept ? "Утверждать не нужно. Решите до выхода." : a.sensitive ? "Тема касается здоровья, права, финансов или безопасности, поэтому без вашего решения статья не выйдет. Перед утверждением покажите текст своему специалисту." : "Утвержденная статья уходит в расписание публикации."}</p>}
    </section>
  );
}

/** Статья выйдет без человека: решение не нужно, место для нее готово, ничего не держит. Обещаем только тогда. */
const goesAlone = (a: ArticleDetail) => !needsDecision(a) && a.publish_target?.ready === true && !a.stopped;

/** Переделка текста статьи на сайте. Посты соцсетей меняются в своих вкладках. */
const hasDraft = (d: ArticleDetail["site_draft"]): d is PostDraft => !!d && (d.can_rewrite || d.versions.length > 0 || d.edited);
function SiteDraft({ a, d, onDone, onStale, reread }: { a: ArticleDetail; d: PostDraft; onDone: (a: ArticleDetail) => void; onStale: () => void; reread: () => void }) {
  const api = useApi();
  const me = useMe();
  const { busy, error, act } = useDraftAct(SITE_ERROR, onDone, onStale);
  return (
    <section className="card stack" aria-label="Текст на сайте">
      {error && <Banner kind="crit">{error}</Banner>}
      <DraftEdit articleId={a.id} channel="site" d={d} auto={goesAlone(a)} busy={busy} act={act} reread={reread}
        apply={decides(me) ? () => api.decideArticle(a.id, { decision: "approve", content_sha256: a.content_sha256 }) : undefined} />
    </section>
  );
}

/** Подпись статьи на выбранной площадке: сайт и Дзен настраивают порознь. */
function PageSign({ a, call, onDone, onStale, reread }: { a: ArticleDetail; call: PageCallInfo; onDone: (a: ArticleDetail) => void; onStale: () => void; reread: () => void }) {
  const api = useApi();
  const { busy, error, act } = useDraftAct(SITE_ERROR, onDone, onStale);
  return (
    <>
      {error && <Banner kind="crit">{error}</Banner>}
      <PostCall article={a} channel={call.channel} call={call} busy={busy} act={act} onSaved={reread} />
      {call.to_dzen && <p className="small muted">Ленту для Дзена собирает ваш сайт, поэтому эта подпись попадет и в Дзен. Слова «закажите» и «купите» в ней не ставим: в Дзене это реклама.</p>}
      {call.plugin && (call.text || call.channel === "dzen") && <p className="small muted">Чтобы у сайта и Дзена были разные подписи, на сайте нужен плагин Echo AI Connect версии 1.8.0. {call.channel === "site" ? "Со старым статья выйдет без подписи." : "Старый подпись в Дзен не поставит."} <a href={api.sitePluginUrl()}>Скачать плагин</a></p>}
    </>
  );
}

export default function ArticleView() {
  const { id = "" } = useParams();
  return <ArticleCard id={id} />;
}

/** Сервер еще переделывает текст или рисует картинку этой статьи: сайт, посты. */
const working = (a: ArticleDetail | null | undefined) => !!a && (!!a.site_draft?.busy || !!a.site_picture?.busy || !!a.announcements?.some((p) => p.draft?.busy || p.picture?.busy));

/** Свернутую вкладку не дергаем. Перечитываем не дольше 6 минут: сервер сам снимает «выполняется» через 5. */
function useReadAgain(waiting: boolean, read: () => void) {
  const latest = useRef(read);
  latest.current = read;
  useEffect(() => {
    if (!waiting) return;
    let left = 72;
    const timer = setInterval(() => {
      if (document.visibilityState === "hidden") return;
      latest.current();
      if (--left === 0) clearInterval(timer);
    }, 5000);
    return () => clearInterval(timer);
  }, [waiting]);
}

/** Статья по каналам: отдельной страницей, внутри плана месяца или строки списка (embedded: заголовок и дату показывает сам
 * экран). channel: канал выбрали снаружи, вкладок нет. onChange: клиент что-то изменил, экран перечитывает метки каналов.
 * stamp: снаружи сменили подписи, статью нужно перечитать. */
export function ArticleCard({ id, embedded = false, channel, stamp = 0, onChange }: { id: string; embedded?: boolean; channel?: string; stamp?: number; onChange?: () => void }) {
  const [params, setParams] = useSearchParams();
  const listPath = params.get("section") === "published" ? "/articles?section=published" : "/articles";
  const api = useApi();
  const me = useMe();
  const { refreshQuiet } = useSession();
  const q = useAsync(() => api.getArticle(id), [api, id]);
  const [override, setShown] = useState<ArticleDetail | null>(null);
  const answers = useRef(0); // сколько раз клиент получил ответ на свое действие
  const setOverride = (next: ArticleDetail | null) => { answers.current += 1; setShown(next); onChange?.(); };
  // перечитать тихо: недописанная просьба остается в поле
  const reread = () => { api.getArticle(id).then(setOverride, () => undefined); };
  // просьба начата до перезагрузки или в другом окне: пока сервер пишет или рисует, перечитываем сами; список трогаем,
  // только когда все готово
  useReadAgain(working(override && override.id === id ? override : q.status === "ready" ? q.data : null), () => {
    const before = answers.current;
    // пока читали, клиент что-то решил: прочитанное старше его ответа, не подменяем
    api.getArticle(id).then((next) => { if (answers.current === before) (working(next) ? setShown : setOverride)(next); }, () => undefined);
  });
  const seen = useRef(stamp);
  useEffect(() => {
    if (seen.current === stamp) return;
    seen.current = stamp;
    api.getArticle(id).then(setShown, () => undefined);
  }, [api, id, stamp]);
  const [noticeFor, setNoticeFor] = useState<{ id: string; text: string; held?: boolean } | null>(null);
  const [side, setSide] = useState("site"); // чью подпись показывает предпросмотр: сайта или Дзена
  const notice = noticeFor && noticeFor.id === id ? noticeFor.text : null; // предупреждение относится к одной статье
  // Решение относится к одной статье: при смене адреса показываем свежие данные новой статьи.
  const shown = override && override.id === id ? override : null;

  if (q.status === "loading") return (<>{!embedded && <PageHead title="Статья" />}<LoadingBlock rows={6} label="Загружаем статью" /></>);
  if (q.status === "error") {
    const notFound = q.error instanceof ApiRequestError && q.error.status === 404;
    return (
      <>
        {!embedded && <PageHead title="Статья" />}
        <ErrorState title={notFound ? "Такой статьи нет" : "Не удалось загрузить статью"} hint={notFound ? "Возможно, ссылка устарела." : errorText(q.error)} onRetry={notFound ? undefined : q.retry} />
        {!embedded && <Link to={listPath}>К списку статей</Link>}
      </>
    );
  }
  const a = shown ?? q.data;
  const saved = (promotionHold(me) || (noticeFor?.id === id && noticeFor.held)) && a.status !== "published" ? heldArticle(a) : null;
  const st = saved?.badge ?? (!decides(me) && needsDecision(a) ? heldArticle(a).badge : workBadge(a));
  const release = releaseStatus(a);
  const posts = saved ? [] : a.announcements ?? [];
  const siteWaits = !!a.site_draft?.edited && !a.site_draft.approved;
  const calls = saved ? [] : a.site_calls ?? [];
  const call = calls.find((c) => c.channel === side) ?? calls[0];
  const both = calls.length > 1;
  const tabs = [{ id: "site", label: channelLabel({ channel: "site", to_dzen: a.to_dzen }), mark: siteWaits ? "ждет «Утвердить»" : undefined }, ...posts.map(channelTab)];
  const tab = channel ?? tabs.find((t) => t.id === params.get("channel"))?.id ?? "site";
  const noText = tabs.every((t) => t.id !== tab);
  const pick = (channel: string) => setParams((p) => { p.set("channel", channel); return p; }, { replace: true });
  // Все вкладки остаются на странице: недописанная просьба не пропадает при переходе в другой канал.
  const panel = (to: string) => channel ? { hidden: tab !== to } : posts.length ? { role: "tabpanel", id: `ch-panel-${to}`, "aria-labelledby": `ch-${to}`, hidden: tab !== to } : {};
  const reload = (text: string) => { setNoticeFor({ id, text }); setOverride(null); q.retry(); };
  const siteGone = () => reload("Статья уже выходит или вышла. Мы обновили данные.");
  // обложку показывает блок «Картинка», второй раз в тексте она не нужна
  const draft = !saved && editsDrafts(me) && hasDraft(a.site_draft) ? a.site_draft : null;
  const offer = draft?.offer ?? null;
  const asks = !saved && a.status === "in_review";
  const picture = !saved && editsDrafts(me) && drawsPicture(a.site_picture) ? a.site_picture : null;
  return (
    <>
      {!embedded && <PageHead title={a.title} sub={<span className="row" style={{ gap: 8 }}>{st !== AUTO_ACCEPT_BADGE && <Badge tone={st.tone}>{st.label}</Badge>}<span className="small">{saved?.caption ?? articleDateCaption(release, a.publish_at, fmtDate, a.publish_target, a.waits_numbers, a.stopped) ?? `Обновлена: ${fmtDate(a.updated_at)}`}</span></span>}>
        <Link className="btn sm" to={listPath}>К списку</Link>
      </PageHead>}
      {notice && <Banner kind="warn">{notice}</Banner>}
      {!saved && a.publish_target && publishBlocked(release, a.publish_target) && (
        <Banner kind="warn">
          <p>{withContact(publishBlockText(a.publish_target, me.site?.url))}</p>
          <p>
            {a.publish_target.kind === "tilda" && a.publish_target.reason === "needs_attention" ? (
              withContact("Доступ к репозиторию и блог на Тильде одновременно: напишите нам, мы отключим лишнее.")
            ) : isOwner(me) ? (
              <Link className="btn sm" to={publishBlockLink(a.publish_target)}>
                {a.publish_target.reason === "engine_unknown" || a.publish_target.reason === "engine_changed" ? "Проверить движок сайта" : a.publish_target.reason === "place_unknown" ? "Подключить блог" : a.publish_target.reason === "place_conflict" ? "Открыть «Подключение блога»" : a.publish_target.kind === "repo" ? "Открыть доступ к репозиторию" : "Подключить блог"}
              </Link>
            ) : isSeat(me) ? (
              "Подключением занимается ваш менеджер Echo AI."
            ) : (
              "Подключить доступ может владелец проекта."
            )}
          </p>
        </Banner>
      )}
      {!saved && serverPending(release, a.publish_target) && (
        <Banner kind="info">
          <p data-server-pending>{publishBlockText({ ready: false, kind: "tilda", reason: "server_pending" })}</p>
        </Banner>
      )}
      {!saved && a.stopped && a.publish_target?.ready !== false && ( // о подключении говорят плашки выше
        <Banner kind="info">
          <p data-release-stop={a.stopped}>{releaseStopText(a.stopped, a.stopped_index, fmtDate, true)}</p>
          {decides(me) && releaseStopLink(a.stopped, isTeam(me)) && <Link className="btn sm" to={releaseStopLink(a.stopped, isTeam(me))!}>Подробнее</Link>}
        </Banner>
      )}
      {!saved && a.waits_numbers && (!a.stopped || a.stopped === "merge") && (
        <Banner kind="info">
          <p data-numbers-wait>{NUMBERS_WAIT_NOTE}</p>
        </Banner>
      )}
      {!saved && formatPending(release, a.publish_target) && (
        <Banner kind="info">
          <p data-format-pending>Доступ к репозиторию сайта сохранен. Статья выйдет после подтверждения формата (папка и адрес страниц). Чего не хватает, написано на экране «Подключение блога».</p>
        </Banner>
      )}
      {!saved && manualSection(release, a.publish_target) && (
        <Banner kind="info">
          <p data-manual-section>Статья утверждена. Сами класть статьи в раздел вашего сайта мы пока не умеем: поставьте ее на сайт по блоку «Публикация статьи» ниже и укажите адрес страницы: мы сверим, что он на вашем сайте, и отметим статью вышедшей.</p>
        </Banner>
      )}
      {a.site_state && articleSiteNote(a.site_state) && (
        <Banner kind={a.site_state.kind === "published_note" || (a.site_state.kind === "awaiting_page" && a.site_state.stuck) ? "warn" : "info"}>
          <p data-site-state={a.site_state.kind}>{articleSiteNote(a.site_state)}</p>
          {a.site_state.kind === "awaiting" && (
            <p className="small">
              {safePrUrl(a.site_state.pr_url) ? (
                <a href={safePrUrl(a.site_state.pr_url) ?? undefined} target="_blank" rel="noopener noreferrer">Открыть запрос на слияние на GitHub</a>
              ) : (
                "Ссылки на запрос нет: доступ к репозиторию отключен или репозиторий сменился. Найдите запрос в вашем репозитории, в ветках echo/…"
              )}
            </p>
          )}
        </Banner>
      )}
      {noText && <p className="muted">Текста для этой площадки у статьи нет.</p>}
      {posts.length > 0 && !channel && (
        <>
          <ScrollTabs items={tabs} value={tab} onChange={pick} label="Каналы" idPrefix="ch" />
          {editsDrafts(me) && <p className="small muted">В каждом канале свой текст. Меняете один, остальные остаются прежними. Исправили ошибку в одном, проверьте и другие.</p>}
        </>
      )}
      <div {...panel("site")}>
        <div className="draft-cols" data-two={!!draft || asks}>
          <div className="stack">
            {a.client_comment && <Banner kind="info"><b>{decides(me) ? "Ваш комментарий" : "Комментарий клиента"}:</b> {a.client_comment}</Banner>}
            {a.to_dzen && !saved && <p className="small muted">Дзен возьмет эту статью с сайта, отдельно менять текст не нужно. Вышла ли она в канале, видно в Студии Дзена.</p>}
            <section className="card stack">
              {(channel || offer) && <div className="row"><h2>{both ? "Статья на сайте и в Дзене" : "Статья на сайте"}</h2>{offer && <Badge tone="warn">Новый вариант</Badge>}</div>}
              {both && (
                <div className="stack">
                  <div className="row" role="group" aria-label="Предпросмотр">
                    {calls.map((c) => <button key={c.channel} type="button" className="chip" aria-pressed={c === call} onClick={() => setSide(c.channel)}>{channelName(c.channel)}</button>)}
                  </div>
                  <p className="small muted">Текст один, подписи разные.</p>
                </div>
              )}
              {isTeam(me) && <p className="small muted">Описание для поиска: {a.meta_description || "нет данных"}</p>}
              {offer && offer.title && offer.title !== a.title && <p>Новый заголовок: <b>{a.title}</b></p>}
              {embedded ? <div className="plan-text" tabIndex={0} role="group" aria-label="Текст статьи"><Body a={a} cover={!picture} sign={call?.text} /></div> : <Body a={a} cover={!picture} sign={call?.text} />}
              {call?.open && editsDrafts(me) && <PageSign key={call.channel} a={a} call={call} onDone={setOverride} onStale={siteGone} reread={reread} />}
              {offer?.blocks && (
                <details className="compare"><summary>Сравнить с текущим текстом</summary>
                  <div className="plan-text" tabIndex={0} role="group" aria-label="Текущий текст статьи">{offer.title && <p><b>{offer.title}</b></p>}<Body a={{ ...a, blocks: offer.blocks }} cover={false} /></div>
                </details>
              )}
            </section>
          </div>
          {(draft || asks) && (
            <div className="stack draft-side">
              {draft && <SiteDraft key={`site-${a.id}`} a={a} d={draft} onDone={setOverride} onStale={siteGone} reread={reread} />}
              {asks && <Decision a={a} offer={!!offer} onDone={(n) => { setNoticeFor(null); setOverride(n); }} onStale={reload} onHold={() => {
                setNoticeFor({ id, held: true, text: "Статья не утверждена. Согласование сейчас недоступно. Текст сохранен для просмотра." });
                void refreshQuiet();
              }} />}
            </div>
          )}
          {picture && <div className="card draft-below"><PostPicture key={`pic-${a.id}`} article={a} channel="site" p={picture} locked={false} onDone={setOverride} onStale={siteGone} /></div>}
        </div>
        {!saved && a.publish_target?.kind !== "tilda" && !me.site?.tilda_connected && (a.status === "approved" || a.status === "scheduled" || a.status === "published" || a.status === "failed") && <ManualPublishing key={a.id} articleId={a.id} stopped={Boolean(a.stopped)} onPublished={() => { q.retry(); onChange?.(); }} />}
      </div>
      {posts.map((p) => (
        <div key={`${a.id}-${p.channel}`} {...panel(p.channel)}>
          <PostPanel article={a} a={p} onDone={setOverride} onSaved={reread} onStale={() => reload("Анонс уже отправляется или вышел. Мы обновили данные.")} />
        </div>
      ))}
    </>
  );
}
