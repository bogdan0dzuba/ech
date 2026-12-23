import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type AuditCheck, type AuditClaimCheck, type AuditPages, type AuditScore, type AuditSeverity, type AuditSummary, type AuditCheckStatus, type AuditReportDetail, type AuditStatus, type AuditTotals } from "../api/types";
import { useMe } from "../auth/session";
import { SITE_URL } from "../brand";
import { clearPendingKey, extractAuditKey, pendingKey } from "../auditKey";
import { errorText } from "../errors";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, plural, toast, useAsync, type Tone } from "../ui/kit";
import { withContact } from "../ui/contact";

/** Тексты ошибок экрана «Аудит сайта»: общие тексты кабинета говорят про другие действия (поиск сайта, подключение). */
export function auditErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "not_found") return "Отчет не найден или ссылка устарела. Проверьте ссылку или ключ: он должен быть из вашего отчета на сайте echo-ai.tech. Отчет, который уже привязан к другому кабинету, привязать нельзя. Ссылка с сайта действует 10 минут: если вход занял больше, нажмите кнопку на странице отчета еще раз.";
    if (e.code === "report_locked") return "Полный отчет больше недоступен. Обновляем открытую часть.";
    if (e.code === "bad_key") return "Это не похоже на ключ отчета. Вставьте ссылку на отчет целиком или ключ из 43 знаков.";
    if (e.code === "owner_only") return "Привязать отчет может только владелец кабинета. Попросите его выполнить это действие.";
    if (e.code === "limit_reached") return "В кабинете уже собрано максимальное число отчетов. Напишите нам, если нужен еще один.";
    if (e.code === "rate_limited") return "Слишком много попыток. Подождите немного и повторите.";
    if (e.code === "not_ready") return "Отчет еще не готов. Подождите, пока закончится проверка.";
  }
  return errorText(e);
}

const STATUS: Record<AuditStatus, { label: string; tone?: Tone }> = {
  queued: { label: "В очереди", tone: "accent" },
  running: { label: "Проверяется", tone: "accent" },
  done: { label: "Готов", tone: "ok" },
  failed: { label: "Не удалось проверить", tone: "crit" },
};
const CHECK: Record<AuditCheckStatus, { label: string; tone?: Tone }> = {
  ok: { label: "В порядке", tone: "ok" },
  problem: { label: "Проблема", tone: "warn" },
  no_data: { label: "Нет данных" },
};
const SITE_NOTE: Record<string, string> = {
  bad_response: "Главная страница ответила ошибкой: результаты по ней неполные.",
  bot_check: "Сайт закрыт проверкой от роботов: часть проверок выполнить не удалось.",
  unavailable: "Сайт не открылся: результаты нельзя считать «проблем нет».",
};

const SEVERITY: Record<AuditSeverity, { label: string; tone?: Tone }> = {
  error: { label: "Ошибка", tone: "crit" },
  warning: { label: "Предупреждение", tone: "warn" },
  info: { label: "Справка" },
};

/** Имя сайта для людей, а у кириллического домена рядом адрес в punycode: так видно, что это за адрес на самом деле (похожие по виду домены). */
function DomainNote({ domain, shown }: { domain: string; shown: string }) {
  return domain !== shown ? <span className="small muted"> (в латинской записи: {domain})</span> : null;
}

function ScoreLine({ name, s }: { name: string; s: AuditScore }) {
  return (
    <li className="list-item" style={{ cursor: "default", alignItems: "flex-start" }}>
      <div className="grow stack" style={{ gap: 4 }}>
        <div className="title">{name}</div>
        {s.value === null && <div className="small">Нет данных: оценку поставить нельзя.</div>}
        <ul className="small muted" style={{ margin: 0, paddingLeft: 18 }}>
          {s.explain.map((t, i) => <li key={i}>{t}</li>)}
        </ul>
      </div>
      <b style={{ fontSize: 22 }}>{s.value === null ? "нет данных" : `${s.value} из 100`}</b>
    </li>
  );
}

/** Оценки SEO и GEO, число ошибок и главное. Оценка Echo AI по перечню проверок: не оценка Google или Яндекса, позиций не обещает. */
function SummaryCard({ s }: { s: AuditSummary }) {
  return (
    <section className="card stack" aria-labelledby="score-h">
      <div className="panel-title">
        <h2 id="score-h">Оценки</h2>
      </div>
      {!s.final && <p className="small muted">Оценка предварительная: страницы сайта еще проверяются.</p>}
      <ul className="list" style={{ listStyle: "none", margin: 0, padding: 0 }}>
        <ScoreLine name="SEO" s={s.scores.seo} />
        <ScoreLine name="GEO (видимость для нейросетей: только проверяемые факты)" s={s.scores.geo} />
      </ul>
      <p className="small">
        Найдено: ошибок {s.counts.errors}, предупреждений {s.counts.warnings}, справок {s.counts.info}.
      </p>
      {s.top_problems.length > 0 && (
        <div className="small">
          <b>Главное, что мешает:</b> {s.top_problems.map((p) => p.title).join(", ")}.
        </div>
      )}
      <p className="small muted">{s.note}</p>
    </section>
  );
}

const STOP: Record<string, string> = {
  cap: "достигнут потолок в 100 страниц",
  budget: "вышло время обхода",
  limited: "сайт ограничил запросы (ответ 403 или 429)",
  errors: "сайт несколько раз подряд ответил ошибкой",
  delay: "сайт просит делать запросы реже, чем мы можем",
  robots: "файл robots.txt недоступен",
};

function PagesCard({ p, locked }: { p: AuditPages; locked: boolean }) {
  if (p.status === "no_data") {
    return (
      <section className="card stack" aria-labelledby="pages-h">
        <div className="panel-title">
          <h2 id="pages-h">Страницы сайта</h2>
        </div>
        <p className="small">Нет данных: {p.reason ?? "страницы не проверялись"}.</p>
      </section>
    );
  }
  return (
    <section className="card stack" aria-labelledby="pages-h">
      <div className="panel-title">
        <h2 id="pages-h">Страницы сайта</h2>
      </div>
      <p>
        {p.scope === "first_10" ? `Проверено страниц: ${p.total}. В открытой части первые ${p.checked} из ${p.total} проверенных.` : `Проверено страниц: ${p.checked}${p.total > p.checked ? ` из ${p.total} найденных` : ""}.`}
        {p.partial && p.stop && STOP[p.stop] ? ` Обход остановлен: ${STOP[p.stop]}, поэтому часть страниц не проверена.` : ""}
      </p>
      {locked && p.scope === "first_10" && <p className="small muted">В открытой части показаны проблемы первых 10 страниц без адресов. Остальное откроется, когда вы оставите контакт.</p>}
      {locked && p.scope === "all" && <p className="small muted">Адреса страниц и советы откроются, когда вы оставите контакт.</p>}
      {p.issues.length === 0 ? (
        <p className="small muted">Проблем на проверенных страницах не найдено.</p>
      ) : (
        <ul className="list" style={{ listStyle: "none", margin: 0, padding: 0 }}>
          {p.issues.map((i) => (
            <li key={i.id} className="list-item" style={{ cursor: "default", alignItems: "flex-start" }}>
              <div className="grow stack" style={{ gap: 4 }}>
                <div className="title">{i.title}</div>
                <div className="small muted">
                  Страниц: {i.count}
                  {i.of ? ` из ${i.of}` : ""}
                </div>
                {i.pages && i.pages.length > 0 && <div className="small muted mono">{i.pages.join(", ")}</div>}
                {i.fix && (
                  <div className="small">
                    <b>Что сделать:</b> {i.fix}
                  </div>
                )}
              </div>
              <Badge tone={SEVERITY[i.severity]?.tone}>{SEVERITY[i.severity]?.label ?? i.severity}</Badge>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function TotalsLine({ t }: { t: AuditTotals | null }) {
  if (!t) return <span className="small muted">Нет данных: проверка не закончена.</span>;
  return (
    <span className="small muted">
      {plural(t.problems, "проблема", "проблемы", "проблем")}, в порядке: {t.ok}, нет данных: {t.no_data}
    </span>
  );
}

/** Привязка отчета: ссылка или ключ с лендинга. Ключ отправляется только на сервер кабинета и нигде не сохраняется. */
function ClaimForm({ onClaimed }: { onClaimed: (id: string, claimed: boolean) => void }) {
  const api = useApi();
  const me = useMe();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const isOwner = me.membership_role === "owner";

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const key = extractAuditKey(text);
    if (!key) {
      setError(auditErrorText(new ApiRequestError("bad_key", 422)));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const r = await api.claimAuditReport(key);
      setText("");
      onClaimed(r.report.id, r.claimed);
    } catch (err) {
      setError(auditErrorText(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <form className="card stack" onSubmit={(e) => void submit(e)} aria-labelledby="claim-h">
      <div className="panel-title">
        <h2 id="claim-h">Привязать отчет</h2>
      </div>
      <p className="small muted">
        Проверили сайт на echo-ai.tech? Вставьте ссылку на отчет или его ключ: отчет появится здесь. Привязанный отчет видите только вы и участники вашего кабинета. Полный отчет с советами открывается после того, как вы оставите контакт для связи.
      </p>
      <label className="stack" style={{ gap: 6 }}>
        <span className="small">Ссылка или ключ отчета</span>
        <input className="input" value={text} onChange={(e) => setText(e.target.value)} disabled={!isOwner || busy} autoComplete="off" spellCheck={false} maxLength={2000} aria-invalid={error ? true : undefined} />
      </label>
      {!isOwner && <p className="small muted">Привязать отчет может только владелец кабинета.</p>}
      {error && (
        <p className="small" role="alert" style={{ color: "var(--crit)" }}>
          {withContact(error)}
        </p>
      )}
      <div>
        <button className="btn primary" type="submit" disabled={!isOwner || busy || text.trim() === ""}>
          {busy ? "Привязываем…" : "Привязать отчет"}
        </button>
      </div>
    </form>
  );
}

export default function Audit() {
  const api = useApi();
  const nav = useNavigate();
  const me = useMe();
  const q = useAsync(() => api.listAuditReports(), [api, me.user.id, me.client.id]);
  const claimed = (id: string, isNew: boolean) => {
    toast(isNew ? "Отчет привязан к вашему кабинету" : "Этот отчет уже в вашем кабинете");
    nav(`/audit/${id}`);
  };
  return (
    <>
      <PageHead title="Аудит сайта" sub="Бесплатная проверка сайта: что мешает индексации и что поправить в первую очередь. Ничего не обещаем про позиции и трафик: это состояние сайта на день проверки." />
      <div className="stack-lg">
        {q.status === "loading" && <LoadingBlock rows={3} label="Загружаем отчеты" />}
        {q.status === "error" && <ErrorState title="Не удалось загрузить отчеты" hint={auditErrorText(q.error)} onRetry={q.retry} />}
        {q.status === "ready" &&
          (q.data.length === 0 ? (
            <EmptyState title="Отчетов пока нет">Привяжите отчет бесплатного аудита ниже: он появится в этом списке.</EmptyState>
          ) : (
            <ul className="list" style={{ listStyle: "none", margin: 0, padding: 0 }}>
              {q.data.map((r) => (
                <li key={r.id}>
                  <Link className="list-item row-link" to={`/audit/${r.id}`}>
                    <div className="grow">
                      <div className="title">
                        {r.domain_display}
                        <DomainNote domain={r.domain} shown={r.domain_display} />
                      </div>
                      <div className="small muted">{r.checked_at ? `Проверка: ${fmtDate(r.checked_at)}` : `Запущена: ${fmtDate(r.created_at)}`}</div>
                      <TotalsLine t={r.totals} />
                      {r.scores && (
                        <div className="small muted">
                          SEO: {r.scores.seo.value === null ? "нет данных" : `${r.scores.seo.value} из 100`}, GEO: {r.scores.geo.value === null ? "нет данных" : `${r.scores.geo.value} из 100`}
                        </div>
                      )}
                    </div>
                    <Badge tone={STATUS[r.status].tone}>{STATUS[r.status].label}</Badge>
                  </Link>
                </li>
              ))}
            </ul>
          ))}
        <ClaimForm onClaimed={claimed} />
      </div>
    </>
  );
}

function CheckItem({ c }: { c: AuditCheck }) {
  const st = c.status === "problem" && c.severity && SEVERITY[c.severity] ? SEVERITY[c.severity] : CHECK[c.status];
  return (
    <li className="list-item" style={{ cursor: "default", alignItems: "flex-start" }}>
      <div className="grow stack" style={{ gap: 4 }}>
        <div className="title">{c.title}</div>
        <div className="small">{c.summary}</div>
        {c.detail && <div className="small muted">{c.detail}</div>}
        {c.fix && c.status === "problem" && (
          <div className="small">
            <b>Что сделать:</b> {c.fix}
          </div>
        )}
      </div>
      <Badge tone={st.tone}>{st.label}</Badge>
    </li>
  );
}

/** Связь оборвалась или сервер сломался (5xx): про ключ ничего не известно, он остается для следующей попытки. */
const keepsPendingKey = (e: unknown) => e instanceof ApiRequestError && (e.code === "network" || e.status >= 500);

export function AuditReport() {
  const me = useMe();
  const { id = "" } = useParams();
  return <ReportView key={JSON.stringify([me.user.id, me.client.id, id])} id={id} />;
}

function ReportView({ id }: { id: string }) {
  const api = useApi();
  const request = useRef(0);
  const [tick, setTick] = useState(0);
  const q = useAsync(() => api.getAuditReport(id), [api, id, tick]);
  const [pdfBusy, setPdfBusy] = useState(false);
  const data: AuditReportDetail | null = q.status === "ready" ? q.data : null;
  const waiting = data !== null && (data.status === "queued" || data.status === "running");
  const wait = data?.poll_after_ms ?? 1500;

  useEffect(() => {
    if (!waiting) return;
    const t = setTimeout(() => setTick((n) => n + 1), Math.max(1000, wait));
    return () => clearTimeout(t);
  }, [waiting, wait, tick]);

  useEffect(() => {
    function refresh() {
      if (document.visibilityState !== "visible") return;
      request.current++;
      setPdfBusy(false);
      setTick((n) => n + 1);
    }
    function restored(e: PageTransitionEvent) {
      if (e.persisted) refresh();
    }
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("pageshow", restored);
    return () => {
      request.current++;
      document.removeEventListener("visibilitychange", refresh);
      window.removeEventListener("pageshow", restored);
    };
  }, [api]);

  async function pdf() {
    if (!data || pdfBusy || data.id !== id) return;
    const seq = ++request.current;
    setPdfBusy(true);
    try {
      const blob = await api.getAuditPdf(data.id, data.locked ? "preview" : "full");
      if (request.current !== seq) return;
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `echo-ai-audit-${data.domain}.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (e) {
      if (request.current !== seq) return;
      if (e instanceof ApiRequestError && (e.code === "report_locked" || [401, 403, 404].includes(e.status))) {
        setTick((n) => n + 1);
      }
      toast(auditErrorText(e));
    } finally {
      if (request.current === seq) setPdfBusy(false);
    }
  }

  if (q.status === "loading" && !data) return (<><PageHead title="Аудит сайта" /><LoadingBlock rows={5} label="Загружаем отчет" /></>);
  if (q.status === "error") {
    const gone = q.error instanceof ApiRequestError && q.error.code === "not_found";
    return (
      <>
        <PageHead title="Аудит сайта" />
        {gone ? (
          <EmptyState title="Отчет не найден" action={<Link className="btn" to="/audit">К списку отчетов</Link>}>
            Такого отчета нет в вашем кабинете.
          </EmptyState>
        ) : (
          <ErrorState title="Не удалось загрузить отчет" hint={auditErrorText(q.error)} onRetry={q.retry} />
        )}
      </>
    );
  }
  if (!data) return null;
  const full = data.full;
  const teaser = data.preview;
  const problems = full ? full.checks.filter((c) => c.status === "problem") : [];
  const rest = full ? full.checks.filter((c) => c.status !== "problem") : [];
  const totals = full?.totals ?? teaser?.totals ?? null;
  return (
    <>
      <PageHead
        title={data.domain_display}
        sub={
          <>
            {data.checked_at ? `Состояние сайта на ${fmtDate(data.checked_at)}.` : "Проверка еще не закончена."}
            {data.domain !== data.domain_display && ` Адрес в латинской записи: ${data.domain}.`}
          </>
        }
      >
        <Link className="btn" to="/audit">
          Все отчеты
        </Link>
        {data.status === "done" && (
          <button className="btn" type="button" onClick={() => void pdf()} disabled={pdfBusy}>
            {pdfBusy ? "Готовим PDF…" : data.locked ? "Скачать открытую часть в PDF" : "Скачать полный PDF"}
          </button>
        )}
      </PageHead>
      <div className="stack-lg">
        {waiting && (
          <Banner kind="info">
            {data.progress?.stage === "pages"
              ? `Проверки сайта готовы, проверяем страницы${data.progress.pages_total && data.progress.pages_checked !== null ? `: ${data.progress.pages_checked} из ${data.progress.pages_total}` : ""}. Это может занять около двух минут. Страница обновится сама.`
              : "Сайт проверяется, обычно это занимает меньше минуты. Страница обновится сама."}
          </Banner>
        )}
        {data.status === "failed" && <Banner kind="crit">{data.error?.message ?? "Не удалось проверить сайт."} Запустите проверку заново на echo-ai.tech и привяжите новый отчет.</Banner>}
        {data.site_status && SITE_NOTE[data.site_status] && <Banner kind="warn">{SITE_NOTE[data.site_status]}</Banner>}
        {totals && (
          <section className="card stack" aria-labelledby="sum-h">
            <div className="panel-title">
              <h2 id="sum-h">Итог</h2>
            </div>
            <p>
              Проверок: {totals.checks}. Проблем: {totals.problems}, в порядке: {totals.ok}, нет данных: {totals.no_data}.
            </p>
            <p className="small muted">«Нет данных» значит, что проверить не удалось (например, сайт закрыт от проверки или счетчик подключен через тег-менеджер). Это не оценка «все хорошо» и не «все плохо».</p>
          </section>
        )}
        {data.summary && <SummaryCard s={data.summary} />}
        {data.pages && <PagesCard p={data.pages} locked={data.locked} />}
        {data.locked && teaser && (
          <>
            <section className="card stack" aria-labelledby="teaser-h">
              <div className="panel-title">
                <h2 id="teaser-h">Самое заметное</h2>
              </div>
              <ul className="list" style={{ listStyle: "none", margin: 0, padding: 0 }}>
                {teaser.checks.map((c) => <CheckItem key={c.id} c={c} />)}
              </ul>
            </section>
            <Banner kind="info">
              <b>Полный отчет с пояснениями и советами откроется, когда вы оставите контакт для связи.</b>{" "}
              {data.lead.open ? (
                <>
                  Оставьте его в форме отчета на <a href={SITE_URL}>echo-ai.tech</a> (в том же браузере, где запускали проверку): отчет в кабинете откроется сам.
                </>
              ) : (
                "Прием контактов сейчас выключен: полный отчет откроется, когда он включится."
              )}
            </Banner>
          </>
        )}
        {full && (
          <>
            {problems.length > 0 && (
              <section className="card stack" aria-labelledby="prob-h">
                <div className="panel-title">
                  <h2 id="prob-h">Что исправить</h2>
                </div>
                <ul className="list" style={{ listStyle: "none", margin: 0, padding: 0 }}>
                  {problems.map((c) => <CheckItem key={c.id} c={c} />)}
                </ul>
              </section>
            )}
            {rest.length > 0 && (
              <section className="card stack" aria-labelledby="rest-h">
                <div className="panel-title">
                  <h2 id="rest-h">Остальные проверки</h2>
                </div>
                <ul className="list" style={{ listStyle: "none", margin: 0, padding: 0 }}>
                  {rest.map((c) => <CheckItem key={c.id} c={c} />)}
                </ul>
              </section>
            )}
            {full.pending.length > 0 && (
              <p className="small muted">
                Дописывается позже: {full.pending.map((p) => p.title).join(", ")}. В итоги это пока не входит.
              </p>
            )}
          </>
        )}
      </div>
    </>
  );
}

/**
 * Ключ отчета, пришедший со ссылки лендинга (#audit=…) и дождавшийся входа. Сам по себе ничего не привязывает:
 * ссылку с чужим ключом мог прислать кто угодно, а привязка занимает место в кабинете навсегда. Поэтому после входа
 * показываем карточку «Привязать отчет о сайте X?» (домен отдает сервер без записи) и привязываем только по нажатию.
 * Отказ сервера и «Не привязывать» стирают ключ; обрыв связи оставляет его до следующего захода.
 * Привязывает только владелец: у участника ключ удаляется с пояснением; в режиме «поддержка» ключ не трогаем.
 */
export function AuditPendingClaim() {
  const api = useApi();
  const me = useMe();
  const nav = useNavigate();
  const asked = useRef(false);
  const [key, setKey] = useState<string | null>(() => pendingKey());
  const [info, setInfo] = useState<AuditClaimCheck | null>(null);
  const [busy, setBusy] = useState(false);
  const isOwner = me.membership_role === "owner" && !me.support;

  useEffect(() => {
    if (asked.current || !key || me.support) return;
    asked.current = true;
    if (!isOwner) {
      clearPendingKey();
      setKey(null);
      toast("Привязать отчет аудита может только владелец кабинета.");
      return;
    }
    api.checkAuditClaim(key).then(
      (r) => {
        if (r.already) {
          clearPendingKey();
          setKey(null);
          toast("Этот отчет уже в вашем кабинете");
          nav(`/audit`, { replace: true });
        } else setInfo(r);
      },
      (e) => {
        if (!keepsPendingKey(e)) clearPendingKey();
        else asked.current = false;
        setKey(null);
        toast(auditErrorText(e));
      },
    );
  }, [api, key, isOwner, me.support, nav]);

  if (!key || !info) return null;
  const drop = () => {
    clearPendingKey();
    setKey(null);
    setInfo(null);
  };
  async function confirm() {
    if (!key) return;
    setBusy(true);
    try {
      const r = await api.claimAuditReport(key);
      drop();
      toast(r.claimed ? "Отчет аудита привязан к вашему кабинету" : "Этот отчет уже в вашем кабинете");
      nav(`/audit/${r.report.id}`, { replace: true });
    } catch (e) {
      if (!keepsPendingKey(e)) drop();
      toast(auditErrorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="card stack" role="region" aria-labelledby="pend-h" style={{ marginBottom: 16 }}>
      <div className="panel-title">
        <h2 id="pend-h">Привязать отчет аудита к кабинету?</h2>
      </div>
      <p>
        По ссылке открыт отчет о сайте <b>{info.report.domain_display}</b>
        <DomainNote domain={info.report.domain} shown={info.report.domain_display} />
        {info.report.checked_at ? ` (проверка от ${fmtDate(info.report.checked_at)})` : ""}.
      </p>
      <p className="small muted">Привязывайте только отчет, который запускали вы или ваша команда: привязанный отчет остается в кабинете. Если вы не проверяли этот сайт, нажмите «Не привязывать».</p>
      <div className="row">
        <button className="btn primary" type="button" onClick={() => void confirm()} disabled={busy}>
          {busy ? "Привязываем…" : "Привязать отчет"}
        </button>
        <button className="btn" type="button" onClick={drop} disabled={busy}>
          Не привязывать
        </button>
      </div>
    </section>
  );
}
