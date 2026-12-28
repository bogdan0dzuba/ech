import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type RepoAccess as Access, type RepoFormatProposal } from "../api/types";
import { useMe } from "../auth/session";
import { clearGithubChoose, githubChoosePending, rememberReturn } from "../connectReturn";
import { githubAppErrorText, repoErrorText, repoReasonText } from "../errors";
import {
  accessExpiryNote,
  APP_AUTO_MERGE_LABEL,
  APP_AUTO_MERGE_RISKS,
  APP_AUTO_MERGE_VERSION,
  APP_CONSENT_LABEL,
  APP_CONSENT_RISKS,
  APP_CONSENT_VERSION,
  APP_DISCONNECT_NOTE,
  APP_REMOTE_NOTE,
  AUTO_MERGE_LABEL,
  AUTO_MERGE_RISKS,
  AUTO_MERGE_VERSION,
  CONSENT_LABEL,
  CONSENT_RISKS,
  CONSENT_VERSION,
  DISCONNECT_NOTE,
  exampleArticleUrl,
  formatReasonTexts,
  GITHUB_TOKEN_URL,
  isApp,
  PRODUCT_CODE_NOTE,
  PRODUCT_CODE_OPTIONS,
  REMOTE_MANUAL,
  REMOTE_OK,
  safeSampleUrl,
} from "../repoAccess";
import { isConnectionChanged } from "../expectedSite";
import { isOwner, isTeam } from "../roles";
import { repoAiTask } from "../setupTasks";
import { ConfirmOff } from "../ui/ConfirmOff";
import { Badge, Banner, fmtDate, LoadingBlock } from "../ui/kit";
import { useAsked } from "../ui/useAsked";
import { useAlive } from "../ui/useAlive";
import { CopyForAi } from "./CopyForAi";
import { GithubAppConnect, RepoChooser } from "./GithubAppConnect";
import { PageEditAsk } from "./PageEditConsent";
import { StepHead } from "./SetupSteps";

/** Пока шел запрос, подключение изменили в другом окне: показать то, что действует на самом деле (Issue #1206). */
const CHANGED = new Set(["superseded", "site_changed", "repo_changed", "no_access", "not_connected", "format_confirmed", "owner_only"]);
const isChanged = (err: unknown) => err instanceof ApiRequestError && CHANGED.has(err.code);

/** Какое подключение показано: другой ключ значит, что начатое для прежнего к нему не относится. */
const linkOf = (d: Access) => (d.status === "none" ? "" : [d.method, d.repo?.toLowerCase(), d.token_mask].join(" "));

type Load = { status: "loading" } | { status: "failed"; message: string } | { status: "ready"; data: Access };

/**
 * Блок «Доступ к репозиторию сайта» (канал «репозиторий сайта», решение 131, docs/SITE-REPO.md, раздел 9): для сайта,
 * собранного из git (Astro, Hugo, Next.js и др.). Статьи выходят запросом на слияние (PR) в репозиторий клиента, сливает его
 * сам клиент. До подключения: шаги «как на GitHub» и «Скопировать задание» (задание только объясняет, токен ИИ не получает),
 * риски и согласие, поля репозитория и токена. Токен создает и вставляет только владелец; в ответах сервера он не возвращается,
 * после отправки поле очищается всегда (и при успехе, и при ошибке), в состоянии экрана токен живет только до отправки.
 * Владелец подключает, проверяет, заменяет и отключает; остальные участники видят только статус.
 * Основной способ, если сервер его предлагает (app_available): приложение Echo AI на GitHub, без токена (docs/GITHUB-APP.md);
 * ключ доступа (токен) остается вторым, свернутым способом. Для доступа через приложение нет маски и срока токена.
 * hideWhenNone: показывать, только если доступ есть (сайт уже не отмечен как собранный из репозитория, а токен остался:
 * его нужно уметь отключить).
 * onChange: доступ, предложение или формат стали другими, статус над карточкой пора перечитать.
 */
export function RepoAccess({ hideWhenNone = false, onChange }: { hideWhenNone?: boolean; onChange?: () => void }) {
  const api = useApi();
  const me = useMe();
  const siteUrl = me.site?.url ?? null;
  const owner = isOwner(me);
  const [load, setLoad] = useState<Load>({ status: "loading" });
  const [repo, setRepo] = useState("");
  const [token, setToken] = useState("");
  const [consent, setConsent] = useState(false);
  const [formOpen, setFormOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [outdated, setOutdated] = useState(false);
  const [reconsent, setReconsent] = useState(false);
  const [amOpen, setAmOpen] = useState(false);
  const [amConsent, setAmConsent] = useState(false);
  const [tokenOpen, setTokenOpen] = useState(false);
  const [noteLink, setNoteLink] = useState<string | null>(null);
  const [detecting, setDetecting] = useState(false);
  const [confirmingFormat, setConfirmingFormat] = useState(false);
  // Автоизучение репозитория: один раз за открытие экрана и после нового подключения (сохранение токена, выбор репозитория)
  const autoDetect = useRef(false);
  // Вернулись с GitHub и репозиториев несколько (?connected=github&choose=1): параметры к этому моменту еще в адресе, а позже их убирает экран,
  // поэтому смотрим один раз при открытии и еще в отметке вкладки (она живет 10 минут, как список на сервере).
  const [params] = useSearchParams();
  const [choosing, setChoosing] = useState(() => (params.get("connected") === "github" && params.get("choose") === "1") || githubChoosePending());
  const loc = useLocation();
  const alive = useAlive();

  // Подключение, которое сейчас на экране. link.no меняется вместе с ним (сохранили, отключили, перечитали другое): ответ об
  // изучении или подтверждении формата, начатом раньше, к новому не относится. read: номер последнего чтения или записи.
  const link = useRef({ no: 0, key: "" });
  const read = useRef(0);
  const reading = useRef(0); // номер чтения, которое еще идет
  const [linkNo, setLinkNo] = useState(0); // то же число для эффекта автоизучения
  const replaced = useCallback((key: string, study = true) => {
    link.current = { no: link.current.no + 1, key };
    setLinkNo(link.current.no);
    autoDetect.current = !study;
    setDetecting(false);
    setConfirmingFormat(false);
  }, []);
  const show = useCallback((data: Access, fresh = false) => {
    read.current += 1;
    if (fresh || linkOf(data) !== link.current.key) replaced(linkOf(data));
    setLoad({ status: "ready", data });
  }, [replaced]);
  const fetchState = useCallback(() => {
    const mine = ++read.current;
    reading.current = mine;
    const actual = () => alive.current && mine === read.current;
    api.getRepoAccess().then(
      (data) => actual() && show(data),
      (e) => {
        if (!actual()) return;
        reading.current = 0;
        setLoad({ status: "failed", message: repoErrorText(e) });
      },
    );
  }, [api, show]);
  // Ответ на действие, которое подключения не меняет: проверка, изучение, формат, согласие. Пока его ждали, начали
  // перечитывать доступ (его могли отключить): ответ мог задержаться в сети и быть старше, поэтому чтение им не отменяем,
  // а начинаем заново. true: перечитываем
  const showAnswer = useCallback((data: Access) => {
    const again = reading.current === read.current;
    if (again) fetchState();
    else show(data);
    return again;
  }, [fetchState, show]);
  useEffect(() => {
    fetchState();
  }, [fetchState]);

  const data = load.status === "ready" ? load.data : null;
  const [confirm, setConfirm] = useAsked(data?.version);

  // первое чтение не изменение: статус над карточкой прочитан тогда же
  const facts = data && JSON.stringify([data.status, data.reason, data.repo, data.auto_merge, data.format, data.proposal?.hash, data.proposal?.confidence, data.proposal?.reasons, data.proposal?.needs_article, data.proposal?.stale]);
  const told = useRef<string | null>(null);
  useEffect(() => {
    if (facts === null) return;
    if (told.current !== null && told.current !== facts) onChange?.();
    told.current = facts;
  }, [facts, onChange]);

  async function detect(auto = false) {
    const mine = link.current.no;
    const actual = () => alive.current && mine === link.current.no;
    setDetecting(true);
    setError(null);
    if (!auto) {
      setNote(null);
      setNoteLink(null);
      setProblem(null);
    }
    try {
      let saved: Access;
      try {
        saved = await api.detectRepoFormat();
      } catch (err) {
        if (!(err instanceof ApiRequestError) || err.code !== "rate_limited") throw err;
        // не чаще раза в 10 секунд: ждем и повторяем один раз
        await new Promise((r) => setTimeout(r, (err.data.retry_after ?? 10) * 1000));
        if (!actual()) return;
        saved = await api.detectRepoFormat();
      }
      if (actual()) showAnswer(saved);
    } catch (err) {
      if (!actual()) return;
      setError(repoErrorText(err));
      if (isChanged(err)) fetchState();
    } finally {
      if (actual()) setDetecting(false);
    }
  }

  async function confirmFormat(hash: string) {
    const mine = link.current.no;
    const actual = () => alive.current && mine === link.current.no;
    setConfirmingFormat(true);
    setError(null);
    setNote(null);
    setNoteLink(null);
    setProblem(null);
    try {
      const saved = await api.confirmRepoFormat(hash);
      if (actual()) showAnswer(saved);
    } catch (err) {
      if (!actual()) return;
      setError(repoErrorText(err));
      if (isChanged(err) || (err instanceof ApiRequestError && (err.code === "proposal_changed" || err.code === "no_proposal"))) fetchState();
    } finally {
      if (actual()) setConfirmingFormat(false);
    }
  }

  const needDetect = owner && data !== null && data.status === "no_format" && (!data.proposal || data.proposal.stale);
  useEffect(() => {
    if (!needDetect || autoDetect.current) return;
    autoDetect.current = true;
    void detect(true);
    // detect читает только api и alive
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [needDetect, linkNo]);

  const has = data !== null && data.status !== "none";
  // Страница открыта со старым текстом согласия (сервер ждет другую версию): сохранять с ним нельзя, нужна свежая страница
  // У доступа через приложение свой текст согласия и своя версия: ответ сервера для такой строки уже про приложение
  const app = data !== null && isApp(data);
  const stale = outdated || (data !== null && data.consent_version !== (app ? APP_CONSENT_VERSION : CONSENT_VERSION));
  // Токен вместо приложения заменяют, не зная его версии у сервера для строки приложения: тогда отвечает сервер (consent_outdated)
  const tokenStale = outdated || (data !== null && !app && data.consent_version !== CONSENT_VERSION);
  const appStale = outdated || (data !== null && data.app_consent_version !== APP_CONSENT_VERSION);
  if (hideWhenNone && data !== null && !has) return null;
  if (hideWhenNone && data === null) return null; // загрузка и сбой чтения: у кого репозитория не было, плашку не показываем

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!data || tokenStale) return;
    const input = { repo: repo.trim(), token: token.trim(), consent, consent_version: CONSENT_VERSION };
    setToken(""); // стираем сразу: и при успехе, и при ошибке
    setBusy(true);
    setError(null);
    setNote(null);
    setNoteLink(null);
    setProblem(null);
    try {
      const saved = await api.saveRepoAccess(input);
      if (!alive.current) return;
      show(saved, true);
      setFormOpen(false);
      setRepo("");
      setConsent(false);
    } catch (err) {
      if (!alive.current) return;
      if (err instanceof ApiRequestError && err.code === "consent_outdated") {
        setConsent(false); // согласие относилось к старому тексту: повторять с этой страницы нельзя, только обновить ее
        setOutdated(true); // причину говорит плашка с кнопкой «Обновить страницу» на месте формы, вторая не нужна
      } else setError(repoErrorText(err));
      if (isChanged(err)) fetchState();
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  // Уходим на GitHub: перед этим запоминаем шаг мастера, чтобы вернуться на него (как у Google)
  async function startApp(mode: "install" | "authorize") {
    if (!data || appStale) return;
    setBusy(true);
    setError(null);
    setNote(null);
    setNoteLink(null);
    setProblem(null);
    try {
      const { url } = await api.startGithubApp(mode, APP_CONSENT_VERSION);
      rememberReturn("github", loc.pathname + loc.search);
      window.location.assign(url);
    } catch (err) {
      if (!alive.current) return;
      setError(githubAppErrorText(err));
      if (err instanceof ApiRequestError && err.code === "consent_outdated") setOutdated(true);
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  function chosen(saved: Access) {
    clearGithubChoose();
    setChoosing(false);
    show(saved, true);
    setFormOpen(false);
    setNote("Репозиторий подключен через приложение GitHub.");
    setNoteLink(null);
    setError(null);
  }
  function closeChooser() {
    clearGithubChoose();
    setChoosing(false);
  }

  async function check() {
    setBusy(true);
    setError(null);
    setNote(null);
    setNoteLink(null);
    setProblem(null);
    const before = link.current.no;
    try {
      const r = await api.checkRepoAccess();
      if (!alive.current) return;
      const { problem: p, ...rest } = r;
      if (showAnswer(rest)) return; // доступ перечитывается: говорить об итоге прежней проверки рано
      if (p) setProblem(repoReasonText(p));
      else if (rest.status === "needs_action" && rest.reason === "forbidden") setNote(isApp(rest) ? "Проверили: репозиторий читается, но запись не подтверждена. Откройте страницу приложения на GitHub («Configure») и примите его права." : "Проверили: репозиторий читается, но запись не подтверждена. Сохраните токен с правом записи.");
      // отказ или отключение видны ниже своим текстом: «читается» рядом с ними было бы неправдой
      else if (rest.status === "active" || rest.status === "no_format") setNote("Проверили: доступ читается.");
      // решение 895 (4): формата нет, значит «Проверить доступ» заново изучает репозиторий (кнопка «Изучить репозиторий
      // заново» делает то же без проверки); сервер пускает одно обращение в 10 секунд, detect подождет и повторит
      // другой репозиторий изучит эффект ниже: второй запрос получил бы отказ по частоте
      if (owner && !p && rest.status === "no_format" && before === link.current.no) void detect(true);
    } catch (err) {
      if (!alive.current) return;
      setError(repoErrorText(err));
      if (isChanged(err)) fetchState();
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  // Повторное согласие с обновленным текстом без нового токена и включение или выключение автослияния (Issue #755)
  async function act(run: () => Promise<Access>, done: string) {
    setBusy(true);
    setError(null);
    setNote(null);
    setNoteLink(null);
    setProblem(null);
    try {
      const saved = await run();
      if (!alive.current) return;
      showAnswer(saved);
      setReconsent(false);
      setAmConsent(false);
      setAmOpen(false);
      setNote(done);
    } catch (err) {
      if (!alive.current) return;
      setError(repoErrorText(err));
      if (err instanceof ApiRequestError && err.code === "consent_outdated") setOutdated(true);
      if (isChanged(err)) fetchState();
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function disconnect() {
    setBusy(true);
    setError(null);
    try {
      const r = await api.disconnectRepoAccess(data?.version);
      if (!alive.current) return;
      if (r.method === "app" || (r.method === undefined && app)) {
        // Приложение у нас ничего не отзывает: стерта только привязка, убрать приложение или репозиторий можно на GitHub
        setNote(APP_REMOTE_NOTE);
        setNoteLink(r.app_page ?? data?.app_page ?? null);
      } else setNote(r.remote_revoked ? REMOTE_OK : REMOTE_MANUAL);
      replaced("", false); // на экране еще прежний репозиторий: до перечитывания его не изучаем
      setConfirm(false);
      setFormOpen(false);
      fetchState();
    } catch (err) {
      if (!alive.current) return;
      setError(repoErrorText(err));
      if (isConnectionChanged(err)) {
        setConfirm(false);
        fetchState();
      }
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  const expiry = data && has ? accessExpiryNote(data) : null;
  const appOn = data?.app_available === true;
  // Приложение удалено из GitHub: чинится только новой установкой, поэтому форма подключения открыта сразу
  const reinstall = app && data?.status === "needs_action" && data.reason === "app_removed";
  const formShown = owner && data !== null && (formOpen || !has || reinstall) && !confirm && !choosing;
  const showForm = formShown && (appOn ? tokenOpen && !tokenStale : !tokenStale);
  const showStale = formShown && tokenStale && (!appOn || tokenOpen);
  const unenforced = data?.auto_merge_unenforced
    ? " Если репозиторий закрытый и на бесплатном тарифе, GitHub защиту и правила не применяет: такие запросы сливаем мы."
    : " Если репозиторий закрытый и на бесплатном тарифе GitHub, запросы со статьями сливаете вы: прежний текст согласия не разрешает это нам."
      + (owner ? " Чтобы их сливали мы, выключите автоматическое слияние и включите снова." : "");
  const amVersion = app ? APP_AUTO_MERGE_VERSION : AUTO_MERGE_VERSION;
  const amRisks = app ? APP_AUTO_MERGE_RISKS : AUTO_MERGE_RISKS;
  const amLabel = app ? APP_AUTO_MERGE_LABEL : AUTO_MERGE_LABEL;

  return (
    <section className="card stack" aria-labelledby="repo-h">
      <div className="panel-title">
        <h2 id="repo-h">
          Доступ к репозиторию сайта
        </h2>
        {data?.status === "active" && <Badge tone="ok">Подключено</Badge>}
        {data?.status === "no_format" && <Badge tone="accent">{data.proposal?.needs_article ? "Нужна статья на сайте" : "Ждет настройки формата"}</Badge>}
        {data?.status === "needs_action" && <Badge tone="warn">Нужно действие</Badge>}
        {data?.status === "none" && <Badge>Не подключено</Badge>}
      </div>

      {load.status === "loading" && <LoadingBlock rows={1} label="Проверяем состояние доступа" />}
      {load.status === "failed" && (
        <Banner kind="crit">
          {load.message}{" "}
          <button className="btn sm" onClick={() => { setLoad({ status: "loading" }); fetchState(); }}>
            Повторить
          </button>
        </Banner>
      )}

      {data && (
        <>
          {has && hideWhenNone && (me.site?.blog_place === "subdomain" || me.site?.blog_place === "none") && (
            <Banner kind="warn">
              Вы ответили, что статьи выходят на поддомене, а доступ к репозиторию сайта еще подключен. Пока он подключен, статьи ждут, чтобы одна статья не вышла на двух адресах. Отключите доступ ниже или поменяйте ответ на «В разделе моего сайта».
            </Banner>
          )}
          {has && (
            <dl className="stack small" style={{ margin: 0 }}>
              <div><dt className="muted">Репозиторий</dt><dd style={{ margin: 0 }}>{data.repo ?? "нет данных"}</dd></div>
              {app ? (
                <div><dt className="muted">Способ</dt><dd style={{ margin: 0 }}>Подключено через приложение GitHub</dd></div>
              ) : (
                <div><dt className="muted">Токен</dt><dd style={{ margin: 0 }}>{data.token_mask ?? "нет данных"}</dd></div>
              )}
              <div><dt className="muted">Последняя проверка</dt><dd style={{ margin: 0 }}>{fmtDate(data.checked_at)}</dd></div>
              {data.format && (
                <div>
                  <dt className="muted">Формат статьи</dt>
                  <dd style={{ margin: 0 }}>папка {data.format.dir ?? "нет данных"}, адрес {data.format.url ?? "нет данных"}</dd>
                </div>
              )}
            </dl>
          )}

          {app && data.app_page && (
            <p className="small" style={{ margin: 0 }}>
              <a href={data.app_page} target="_blank" rel="noopener noreferrer">Настроить приложение на GitHub</a>
              <span className="muted"> (кнопка «Configure»: сменить репозитории или удалить приложение)</span>
            </p>
          )}
          {expiry && expiry.tone === "info" && <p className="small muted" data-expiry="info">{expiry.text}</p>}
          {expiry && expiry.tone !== "info" && <Banner kind={expiry.tone === "crit" ? "crit" : "warn"}>{expiry.text}</Banner>}

          {data.status === "no_format" && detecting && <p className="small" role="status" data-detecting>Изучаем ваш репозиторий…</p>}
          {data.status === "no_format" && !detecting && data.proposal && !data.proposal.stale && (
            <FormatProposal p={data.proposal} owner={owner} busy={busy || confirmingFormat} onConfirm={() => void confirmFormat(data.proposal?.hash ?? "")} />
          )}
          {data.status === "no_format" && !detecting && (!data.proposal || data.proposal.stale) && (
            <Banner kind="info">
              Доступ сохранен. Папку статей и адрес страниц мы определим по образцу из вашего репозитория, а команда Echo AI проверит формат, если он неочевиден. Пока формат не подтвержден, статьи не выходят.
            </Banner>
          )}
          {data.status === "no_format" && owner && !detecting && (
            <div className="row">
              <button className="btn" disabled={busy || confirmingFormat} onClick={() => void detect(false)}>
                Изучить репозиторий заново
              </button>
            </div>
          )}
          {data.status === "active" && (data.format_source === "contract" || data.format_source === "detect") && (
            <p className="small muted" data-format-source>Формат подтвержден вами по предложению Echo AI.</p>
          )}
          {data.status === "active" && data.format_source === "admin" && <p className="small muted" data-format-source>Формат настроила команда Echo AI.</p>}
          {data.status === "active" && !data.auto_merge && (
            <p className="small muted">Статьи приходят в ваш репозиторий запросом на слияние. Слейте его, и после выкладки сайта мы проверим страницу и отметим статью вышедшей.</p>
          )}
          {data.status === "active" && data.auto_merge && (
            <p className="small muted">Статьи приходят в ваш репозиторий запросом на слияние, и не раньше чем через час мы сливаем его сами. После выкладки сайта мы проверим страницу и отметим статью вышедшей.</p>
          )}
          {data.status === "needs_action" && (
            <Banner kind="warn">{repoReasonText(data.reason, data.method) ?? (app ? "Доступ через приложение перестал работать. Проверьте его или подключите заново." : "Доступ перестал работать. Проверьте его или сохраните токен заново.")}</Banner>
          )}
          {data.status === "none" && repoReasonText(data.reason) && <Banner kind="info">{repoReasonText(data.reason)}</Banner>}
          {note && (
            <Banner kind="info">
              {note}
              {noteLink && (
                <>
                  {" "}
                  <a href={noteLink} target="_blank" rel="noopener noreferrer">Открыть страницу приложения на GitHub</a>
                </>
              )}
            </Banner>
          )}
          {problem && <Banner kind="warn">{problem} Статус доступа не менялся.</Banner>}
          {error && <Banner kind="crit">{error}</Banner>}

          {!owner && <p className="small muted">Доступ к репозиторию меняет только владелец проекта.</p>}

          {has && !data.consent_current && !owner && (
            <Banner kind="info">Текст согласия на доступ к репозиторию обновился. Подтвердить его может владелец проекта.</Banner>
          )}
          {owner && has && !data.consent_current && !stale && !confirm && (
            <div className="stack" data-reconsent>
              <Banner kind="warn">Текст согласия обновился после того, как вы сохранили доступ. Пока вы его не подтвердите, команда Echo AI не будет заново настраивать формат статей по вашему репозиторию. {app ? "Заново устанавливать приложение не нужно." : "Новый токен не нужен."}</Banner>
              <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
                {(app ? APP_CONSENT_RISKS : CONSENT_RISKS).map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
              <label className="row small" style={{ alignItems: "flex-start", gap: 8 }}>
                <input type="checkbox" checked={reconsent} onChange={(e) => setReconsent(e.target.checked)} />
                <span>{app ? APP_CONSENT_LABEL : CONSENT_LABEL}</span>
              </label>
              <div className="row">
                <button className="btn primary" disabled={busy || !reconsent} onClick={() => void act(() => api.reconfirmRepoConsent(app ? APP_CONSENT_VERSION : CONSENT_VERSION), "Новый текст согласия подтвержден.")}>
                  {busy ? "Сохраняем…" : "Подтвердить новый текст"}
                </button>
              </div>
            </div>
          )}

          {owner && !isTeam(me) && data.status === "active" && !confirm && <PageEditAsk key={data.repo} />}
          {has && (
            <div className="stack" data-auto-merge>
              <b className="small">Автоматическое слияние</b>
              {data.auto_merge ? (
                <p className="small" style={{ margin: 0 }}>
                  {app
                    ? "Включено: мы сами сливаем свои запросы со статьями не раньше чем через час после открытия, если в них нет ваших правок и GitHub считает запрос готовым к слиянию. Правила основной ветки с обязательными проверками сборки или запросом на слияние без обязательного одобрения не мешают, если приложению не разрешено их обходить. При классической защите ветки, других правилах, обязательном одобрении или разрешении приложению обходить правила запросы сливаете вы." + unenforced
                    : "Включено: мы сами сливаем свои запросы со статьями не раньше чем через час после открытия, если в них нет ваших правок, а у основной ветки нет защиты и правил." + unenforced}
                </p>
              ) : (
                <p className="small muted" style={{ margin: 0 }}>Выключено: запросы со статьями сливаете вы.</p>
              )}
              {data.auto_merge_outdated && (
                <Banner kind="warn">Текст согласия на автоматическое слияние обновился. Пока вы не подтвердите новый, запросы ждут вашего слияния.</Banner>
              )}
              {owner && data.auto_merge && (
                <div className="row">
                  <button className="btn ghost" disabled={busy} onClick={() => void act(() => api.setRepoAutoMerge(false), "Автоматическое слияние выключено. Запросы со статьями будут ждать вашего слияния.")}>
                    Выключить
                  </button>
                </div>
              )}
              {owner && !data.auto_merge && !amOpen && !confirm && (
                <div className="row">
                  <button className="btn" disabled={busy} onClick={() => { setAmOpen(true); setAmConsent(false); }}>
                    {data.auto_merge_outdated ? "Подтвердить новый текст" : "Включить"}
                  </button>
                </div>
              )}
              {owner && !data.auto_merge && amOpen && (data.auto_merge_version !== amVersion || outdated ? (
                <Banner kind="warn">
                  Текст согласия обновился, а эта страница открыта со старым. Обновите страницу и прочитайте новый текст.{" "}
                  <button className="btn sm" type="button" onClick={() => window.location.reload()}>
                    Обновить страницу
                  </button>
                </Banner>
              ) : (
                <div className="stack">
                  <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
                    {amRisks.map((r) => (
                      <li key={r}>{r}</li>
                    ))}
                  </ul>
                  <label className="row small" style={{ alignItems: "flex-start", gap: 8 }}>
                    <input type="checkbox" checked={amConsent} onChange={(e) => setAmConsent(e.target.checked)} />
                    <span>{amLabel}</span>
                  </label>
                  <div className="row">
                    <button className="btn primary" disabled={busy || !amConsent} onClick={() => void act(() => api.setRepoAutoMerge(true, amVersion), "Автоматическое слияние включено.")}>
                      {busy ? "Сохраняем…" : "Включить автоматическое слияние"}
                    </button>
                    <button className="btn ghost" type="button" disabled={busy} onClick={() => { setAmOpen(false); setAmConsent(false); }}>
                      Отмена
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {showStale && (
            <Banner kind="warn">
              Текст согласия обновился, а эта страница открыта со старым. Обновите страницу, прочитайте новый текст и сохраните токен заново.{" "}
              <button className="btn sm" type="button" onClick={() => window.location.reload()}>
                Обновить страницу
              </button>
            </Banner>
          )}

          {owner && has && !confirm && (
            <div className="row">
              <button className="btn" onClick={() => void check()} disabled={busy}>
                {busy ? "Проверяем…" : "Проверить доступ"}
              </button>
              {!formOpen && (
                <button className="btn ghost" onClick={() => { setFormOpen(true); setError(null); setNote(null); setNoteLink(null); setProblem(null); }} disabled={busy}>
                  {app ? "Сменить репозиторий или способ" : "Заменить токен"}
                </button>
              )}
              <button className="btn danger" onClick={() => setConfirm(true)} disabled={busy}>
                Отключить
              </button>
            </div>
          )}
          {owner && confirm && (
            <ConfirmOff busy={busy} onYes={() => void disconnect()} onNo={() => setConfirm(false)}>
              <b>Отключить доступ к репозиторию?</b> {app ? APP_DISCONNECT_NOTE : DISCONNECT_NOTE}
            </ConfirmOff>
          )}

          {owner && data !== null && choosing && <RepoChooser onChosen={chosen} onChanged={fetchState} onClose={closeChooser} />}

          {formShown && appOn && (
            <div className="stack">
              <GithubAppConnect stale={appStale} busy={busy} onStart={(mode) => void startApp(mode)} />
              <div className="row">
                <button className="btn ghost" type="button" aria-expanded={tokenOpen} onClick={() => setTokenOpen((v) => !v)}>
                  {tokenOpen ? "Скрыть: другой способ, ключ доступа (токен)" : "Другой способ: ключ доступа (токен)"}
                </button>
                {has && !reinstall && (
                  <button className="btn ghost" type="button" disabled={busy} onClick={() => { setFormOpen(false); setTokenOpen(false); setToken(""); setConsent(false); }}>
                    Отмена
                  </button>
                )}
              </div>
            </div>
          )}

          {showForm && (
            <div className="stack">
              {!has && siteUrl && (
                <CopyForAi text={repoAiTask({ repo: repo.trim() || null, siteUrl, blogUrl: me.site?.blog_place === "path" ? me.site.blog_url : null })}>
                  Объяснит по шагам, как создать токен на GitHub. Самого токена в задании нет, и ИИ его не получает: вы вставляете его только сюда.
                </CopyForAi>
              )}
              <ol className="steps">
                <li className="step" data-step="repo-token">
                  <StepHead n={1}>Создайте токен на GitHub</StepHead>
                  <p className="small" style={{ margin: 0 }}>
                    Нужен fine-grained token (начинается с github_pat_). Название токена (Token name): Echo AI. «Only select repositories», один репозиторий сайта. Разрешения: Contents и Pull requests, оба Read and write; Metadata: Read-only ставится сам. Workflows, Administration, Secrets и другие не выдавайте. Срок: до года.
                  </p>
                  <p className="small" style={{ margin: 0 }}>
                    <a href={GITHUB_TOKEN_URL} target="_blank" rel="noopener noreferrer">Открыть страницу создания токена на GitHub</a>. Если репозиторий принадлежит организации, токен может ждать одобрения ее администратора.
                  </p>
                </li>
                <li className="step" data-step="repo-save">
                  <StepHead n={2}>Вставьте репозиторий и токен</StepHead>
                  <form className="stack" onSubmit={(e) => void submit(e)} autoComplete="off" aria-label="Токен репозитория сайта">
                    <div className="field">
                      <label htmlFor="repo-name">Репозиторий сайта</label>
                      <input id="repo-name" className="input" value={repo} onChange={(e) => setRepo(e.target.value)} maxLength={300} autoComplete="off" spellCheck={false} placeholder="владелец/название или ссылка github.com" />
                    </div>
                    <div className="field">
                      <label htmlFor="repo-token">Токен</label>
                      <input id="repo-token" className="input" type="password" value={token} onChange={(e) => setToken(e.target.value)} maxLength={300} autoComplete="off" spellCheck={false} />
                      <p className="hint">Токен вставляйте только сюда: не отправляйте его в почту, мессенджеры и ИИ-чат, в том числе нам. После отправки поле очищается.</p>
                    </div>
                    <div className="stack" data-consent-risks>
                      <b className="small">Что важно знать до согласия</b>
                      <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
                        {CONSENT_RISKS.map((r) => (
                          <li key={r}>{r}</li>
                        ))}
                      </ul>
                    </div>
                    <label className="row small" style={{ alignItems: "flex-start", gap: 8 }}>
                      <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
                      <span>{CONSENT_LABEL}</span>
                    </label>
                    <div className="row">
                      <button className="btn primary" type="submit" disabled={busy || !repo.trim() || !token.trim() || !consent}>
                        {busy ? "Проверяем…" : "Проверить и сохранить"}
                      </button>
                      {has && (
                        <button className="btn ghost" type="button" disabled={busy} onClick={() => { setFormOpen(false); setToken(""); setConsent(false); }}>
                          Отмена
                        </button>
                      )}
                    </div>
                  </form>
                </li>
              </ol>
            </div>
          )}
        </>
      )}
    </section>
  );
}

/** Сводка предложения формата простыми словами; кнопка «Подтвердить» только у владельца и только при высокой уверенности. */
function FormatProposal({ p, owner, busy, onConfirm }: { p: RepoFormatProposal; owner: boolean; busy: boolean; onConfirm: () => void }) {
  if (p.confidence !== "high") {
    const reasons = formatReasonTexts(p.reasons);
    return (
      <Banner kind="info">
        <span data-proposal="team">
          <b>{p.needs_article ? "Нужна одна статья на сайте: по ней проверим адрес." : "Формат проверяет команда Echo AI."}</b>
          {reasons.length > 0 && !p.needs_article && (
            <ul className="stack small" style={{ margin: "6px 0 0", paddingLeft: 18 }}>
              {reasons.map((r) => (
                <li key={r}>{r}</li>
              ))}
            </ul>
          )}
        </span>
        {p.product_code && <span className="small" style={{ display: "block", marginTop: 6 }} data-product-code>{PRODUCT_CODE_NOTE}</span>}
      </Banner>
    );
  }
  const example = exampleArticleUrl(p.url);
  const sample = safeSampleUrl(p.sample_url);
  return (
    <div className="stack" data-proposal="high">
      <Banner kind="info">Нужно ваше подтверждение формата статьи: пока статьи не выходят.</Banner>
      <dl className="stack small" style={{ margin: 0 }}>
        <div><dt className="muted">Где появятся файлы</dt><dd style={{ margin: 0 }}>каталог {p.dir ?? "нет данных"}, имя файла {p.file ?? "нет данных"}</dd></div>
        {example && <div><dt className="muted">Пример адреса статьи</dt><dd style={{ margin: 0 }}>{example}</dd></div>}
        {sample && (
          <div>
            <dt className="muted">Существующая статья на вашем сайте</dt>
            <dd style={{ margin: 0 }}><a href={sample} target="_blank" rel="noopener noreferrer">{sample}</a></dd>
          </div>
        )}
        {p.source && <div><dt className="muted">Откуда формат</dt><dd style={{ margin: 0 }}>{p.source === "contract" ? "по файлу .echo-ai.json в вашем репозитории" : "по устройству вашего сайта"}</dd></div>}
      </dl>
      <p className="small" style={{ margin: 0 }}>Статья выходит после слияния запроса и сборки сайта.</p>
      {p.product_code && (
        <div className="stack" data-product-code>
          <Banner kind="warn">{PRODUCT_CODE_NOTE}</Banner>
          <p className="small" style={{ margin: 0 }}>Чтобы запись ограничить, можно выбрать один из вариантов:</p>
          <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
            {PRODUCT_CODE_OPTIONS.map((o) => (
              <li key={o}>{o}</li>
            ))}
          </ul>
        </div>
      )}
      {owner ? (
        <div className="row">
          <button className="btn primary" disabled={busy} onClick={onConfirm}>
            {busy ? "Подтверждаем…" : "Подтвердить"}
          </button>
        </div>
      ) : (
        <p className="small muted">Подтвердить формат может владелец проекта.</p>
      )}
    </div>
  );
}
