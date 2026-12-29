import { useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import type { BlogRecord, BlogView, SiteProbe } from "../api/types";
import { blogErrorText } from "../errors";
import { isOwner } from "../roles";
import { useMe, useSession } from "../auth/session";
import { Badge, Banner, fmtDate, plural, toast } from "../ui/kit";
import { platformOf, providerAccess, type ProviderAccess } from "../found";
import { probeIsFor } from "../wizard";
import { ProviderGuide } from "./ProviderGuide";
import { PROVIDERS } from "../providers";
import { blogAiTask, blogBlockedByDns, guideRecords, parseHostInput, ROW_PROBLEMS, rowHint, rowState, zoneFor } from "../dnsGuide";
import { domainOf } from "../guides-template";
import { ApiRequestError } from "../api/types";
import { CopyForAi } from "./CopyForAi";
import { DnsRecordCard } from "./DnsRecordCard";
import { StepHead } from "./SetupSteps";
import { withContact } from "../ui/contact";

const STATE: Record<BlogView["state"], { label: string; tone?: "ok" | "warn" | "crit" }> = {
  not_configured: { label: "Не подключен" },
  disabled: { label: "Выключен" },
  unverified: { label: "Ждет подтверждения домена", tone: "warn" },
  blocked: { label: "Нужно исправить", tone: "crit" },
  ready: { label: "Домен подтвержден", tone: "ok" },
};

/** Замечания под проверкой (не про одну запись: те показываются у записи, dnsGuide.rowHint). Что не так, словами; технические названия только в скобках «для специалиста». Незнакомый код показываем как есть, без догадок. */
const PROBLEM: Record<string, string> = {
  cname_target_missing: "Ваша запись добавлена верно, но с нашей стороны адрес еще не готов. Ничего менять не нужно: напишите нам, мы исправим.",
  cname_target_wrong: "Ваша запись добавлена верно, но наше имя пока указывает на другой адрес. Ничего менять не нужно: напишите нам, мы исправим.",
  target_caa_blocks: "С нашей стороны пока не готов выпуск защищенного соединения. Ничего менять не нужно: напишите нам, мы исправим.",
  caa_blocks: "Ваш домен не разрешает выпуск защищенного соединения для блога. Разрешите это там, где управляется домен, или напишите нам (для специалиста: записи CAA должны разрешать letsencrypt.org).",
  caa_critical: "В настройках домена есть запись, из-за которой блогу не выдадут защищенное соединение. Удалите ее там, где управляется домен, или напишите нам (для специалиста: запись CAA с незнакомым тегом и флагом 128 удалить либо поставить ей флаг 0).",
};

/** Ошибки сохранения, которые относятся к адресу блога: показываются у поля. */
const HOST_ERRORS = new Set(["bad_host", "host_not_subdomain", "host_reserved", "host_taken"]);

const ISSUE: Record<string, string> = {
  site_mismatch: "Адрес сайта изменили, и адрес блога больше ему не подходит. Верните адрес сайта или задайте другой адрес блога.",
  no_site: "Адрес сайта не сохранен. Сохраните его на первом шаге.",
};

/** Что клиент должен добавить: одна запись (основной путь) или две (запасной путь и блоги, подтвержденные записью TXT). */
function wantedRows(view: BlogView) {
  const rec = view.records;
  if (!rec) return { rows: [] as BlogRecord[], spare: false };
  const cname = rec.cname;
  // Уже подтвержденному блогу показываем то, чем он подтвержден (путь запоминается при проверке, у старых блогов null: A и TXT),
  // независимо от того, включен ли основной путь для новых.
  if (view.ownership.verified) return cname && view.ownership.method === "cname" ? { rows: [cname], spare: false } : { rows: [rec.a, rec.txt], spare: false };
  return view.primary_records === "cname" && cname ? { rows: [cname], spare: true } : { rows: [rec.a, rec.txt], spare: false };
}

/**
 * Три шага с записями домена (Issue #669): где открыть, что добавить (поля как в панели, короткое и полное имя, состояние
 * у каждой записи), как проверить и что делать, если не вышло. Сверху блок «Скопировать задание» с тем же содержимым
 * текстом-заданием. Значения только из ответа API; проверка DNS по кнопке, а после первой проверки и сама (Issue #499).
 */
function DnsSteps({ view, access, owner, busy, past, onCheck }: { view: BlogView; past: boolean; access: ProviderAccess; owner: boolean; busy: string | null; onCheck: () => void }) {
  const wanted = wantedRows(view);
  const zone = zoneFor(view.host, access.kind === "provider" ? access.zone : null, view.site_url);
  const rows = guideRecords(wanted.rows, zone);
  const spare = wanted.spare && view.records ? guideRecords([view.records.a, view.records.txt], zone) : null;
  const cloudflare = access.kind === "provider" && access.provider === "cloudflare";
  // Провайдер неизвестен или Cloudflare: включенный прокси выглядит как «чужой адрес» и «лишняя запись», подсказываем его выключить.
  const proxyMaybe = access.kind !== "provider" || cloudflare;
  const states = rows.map((r) => rowState(view, r.key));
  const found = states.filter((s) => s === "found").length;
  const broken = blogBlockedByDns(view);
  const ready = view.state === "ready" && !broken;
  const checked = Boolean(view.dns.checked_at);
  const other = view.dns.problems.filter((p) => !ROW_PROBLEMS.has(p));
  const trouble = checked && !ready && (states.some((s) => s !== "found") || other.length > 0);
  const n = rows.length;
  const aiText = blogAiTask({ host: view.host ?? rows[0]?.full ?? "", zone, rows, spare, provider: access.kind === "provider" ? PROVIDERS[access.provider].name : null });

  const steps = (
    <ol className="steps">
      <li className="step">
        <StepHead n={1}>Откройте настройки домена</StepHead>
        <ProviderGuide
          access={access}
          recordCount={n}
          fallback={
            <p className="small" style={{ margin: 0 }}>
              Там, где вы покупали домен или где хостинг сайта. Найдите записи домена («DNS» или «Управление зоной») и нажмите «Добавить запись».
            </p>
          }
        />
      </li>
      <li className="step">
        <StepHead n={2}>{n === 1 ? "Добавьте запись" : `Добавьте ${plural(n, "запись", "записи", "записей")}`}</StepHead>
        {rows.map((r, i) => (
          <DnsRecordCard key={r.key} rec={r} n={i + 1} total={n} zone={zone} state={states[i]} hint={rowHint(states[i], r, zone, view.dns.problems, proxyMaybe, view.record_overdue)} cloudflare={cloudflare} />
        ))}
        <p className="xs muted" style={{ margin: 0 }}>
          Остальные записи домена не трогайте.
        </p>
        {spare && (
          <details className="small" data-spare>
            <summary>Панель не принимает такую запись?</summary>
            <div className="stack" style={{ marginTop: 10 }}>
              <p style={{ margin: 0 }}>Тогда вместо нее добавьте эти две.</p>
              {spare.map((r, i) => (
                <DnsRecordCard key={r.key} rec={r} n={i + 1} total={spare.length} zone={zone} cloudflare={cloudflare} />
              ))}
            </div>
          </details>
        )}
      </li>
      <li className="step">
        <StepHead n={3}>Проверьте</StepHead>
        {view.record_overdue && !ready && (
          <Banner kind="warn">
            Прошло больше двух дней, а домен все еще не подтвержден. Проверьте: {n === 1 ? "запись добавлена" : "записи добавлены"} там, где настроены записи домена
            {zone ? ` ${zone}` : ""}{access.kind === "provider" ? ` (по нашей проверке это ${PROVIDERS[access.provider].name})` : ", это не всегда компания, где домен куплен"};
            имя и значение без опечаток{cloudflare ? ", прокси выключен" : ""}. {owner && "Исправили: нажмите «Проверить запись», мы снова будем проверять и сами."}
          </Banner>
        )}
        {!ready && !broken && owner && !view.record_overdue && (
          <p className="small muted" style={{ margin: 0 }}>
            Мы проверяем и сами двое суток после выдачи записей, потом нажмите «Проверить запись».
          </p>
        )}
        <div className="row">
          <button className="btn primary" disabled={busy !== null || !owner} onClick={onCheck}>
            {busy === "check" ? "Проверяем запись…" : "Проверить запись"}
          </button>
          <span className="small muted">{checked ? `Проверено: ${fmtDate(view.dns.checked_at)}` : "Еще не проверяли"}</span>
          {checked && view.dns.status !== null && (
            <Badge tone={found === n ? "ok" : "warn"}>
              Найдено: {found} из {n}
            </Badge>
          )}
        </div>
        {other.map((p) => (
          <Banner key={p} kind="warn">
            {PROBLEM[p] ?? `Замечание по записям домена (код: ${p}).`}
          </Banner>
        ))}
        {trouble && (
          <p className="small" style={{ margin: 0 }} data-trouble>
            <b>Если не получилось:</b> {view.record_overdue ? "" : "записи доходят до суток, проверьте позже. Не выходит: "}отдайте задание ИИ или помощнику (кнопка «Скопировать задание» вверху) {withContact("или напишите нам.")}
          </p>
        )}
      </li>
    </ol>
  );

  if (ready)
    return (
      <div className="stack">
        <Banner kind="info">
          {past
            ? `Место для новых статей теперь сам сайт. Те, что уже вышли в блоге https://${view.host}/, остаются там, пока блог включен.`
            : view.opens_https
              ? `Блог открывается по адресу https://${view.host}/. Ссылку «Блог» на основной сайт можно добавить.`
              : `Домен подтвержден. Статьи выкладываем мы, блог по адресу https://${view.host}/ открывается с выхода первой статьи. Ссылку «Блог» на основной сайт добавляйте, когда эта страница открывается.`}
        </Banner>
        <details className="small">
          <summary>Записи домена</summary>
          <div style={{ marginTop: 10 }}>{steps}</div>
        </details>
      </div>
    );

  return (
    <div className="stack">
      {broken && (
        <Banner kind="warn">
          Домен подтвержден, но блог пока не откроется. {broken === "team" ? "Адрес не готов с нашей стороны: записи домена менять не нужно." : "Что мешает и что с этим делать, видно ниже."}
        </Banner>
      )}
      <p className="small" style={{ margin: 0 }}>
        Блог будет на адресе <b>{view.host}</b>.{broken !== "team" && <> Чтобы адрес заработал, добавьте {n === 1 ? "одну запись" : plural(n, "запись", "записи", "записей")} у компании, где настроен ваш домен.</>}
      </p>
      {broken !== "team" && <CopyForAi text={aiText} />}
      {steps}
    </div>
  );
}

/** Поля настроек по ответу сервера (у неподключенного блога: предложенное имя). */
const fieldsOf = (v: BlogView | null) => ({
  host: v?.host ?? v?.suggested_host ?? "",
  description: v?.description ?? "",
  counter: v?.metrika_id ?? "",
  indexable: v?.indexable ?? true,
});

export const AUTO_CHECK_MS = 15_000;
const AUTO_CHECKS = 20;
const CHECK_LIMIT_MS = 11_000; // предел сервера: проверка не чаще раза в 10 секунд на клиента, секунда запаса

/**
 * Блог на поддомене клиента (Issue #323): имя, записи домена, подтверждение владения доменом. Для сайтов, куда мы не можем
 * публиковать по API (Тильда, Битрикс и др.). Состояние читается из нашей базы, DNS проверяется по кнопке и сам, пока домен не подтвержден.
 * Нет данных = «нет данных»: проверка, на которую DNS не ответил, не считается ни успехом, ни отказом.
 */
/**
 * onlyIfEnabled: клиент ответил «В разделе моего сайта» (решение 768), а блог на поддомене остался включенным. Видна только
 * в этом случае. Блог начат и не подтвержден (unverified): публикатор его не использует, статьям он не мешает, поэтому
 * свернутый пункт «Дополнительно» без статуса и записей домена, с кнопкой выключения (решение 804). Блог работает или
 * подтвержден с ошибками (ready, blocked): полная карточка с предупреждением и открытыми настройками; работающий блог
 * публикатор ждет (place_conflict), а не ставит статью на два адреса.
 * past: место статей уже сам сайт (WordPress), а блог остался от прежнего ответа.
 * onChange: карточка сохранила или проверила блог, статус подключения над ней надо перечитать.
 */
export function BlogCard({ onlyIfEnabled = false, past = false, onChange }: { onlyIfEnabled?: boolean; past?: boolean; onChange?: () => void } = {}) {
  const api = useApi();
  const me = useMe();
  const { refreshQuiet } = useSession();
  const owner = isOwner(me);
  const [view, setView] = useState<BlogView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [host, setHost] = useState("");
  const [description, setDescription] = useState("");
  const [counter, setCounter] = useState("");
  const [indexable, setIndexable] = useState(true);
  const [confirmOff, setConfirmOff] = useState(false);
  const [probe, setProbe] = useState<SiteProbe | null>(null);
  // Ошибка имени поддомена стоит у поля, а не баннером вверху карточки: на телефоне баннер уходит за экран.
  const [hostError, setHostError] = useState<string | null>(null);
  const [hostTried, setHostTried] = useState(false);
  // Имя подставляется само (suggested_host), поле открывается по «Другой адрес» или при ошибке; настройки подключенного блога свернуты.
  const [editHost, setEditHost] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(onlyIfEnabled);
  const hostRef = useRef<HTMLInputElement>(null);

  // Блог изменился, пока здесь правили поля или отвечали на вопрос. refused: сервер поэтому не выполнил нажатую кнопку.
  const [changedNote, setChangedNote] = useState<"refused" | "seen" | null>(null);
  // Последний показанный ответ и поля формы: поздний ответ сравнивает с ними, а не со значениями на момент запроса.
  const shown = useRef<BlogView | null>(null);
  const form = useRef({ host, description, counter, indexable, confirmOff });
  form.current = { host, description, counter, indexable, confirmOff };

  const changed = useRef(onChange);
  changed.current = onChange;

  /** Свой итог (загрузка, сохранение, выключение): форма целиком по ответу. */
  const fill = (v: BlogView) => {
    shown.current = v;
    setView(v);
    const f = fieldsOf(v);
    setHost(f.host);
    setDescription(f.description);
    setCounter(f.counter);
    setIndexable(f.indexable);
    setConfirmOff(false);
    setChangedNote(null);
  };

  /**
   * Чужое изменение (проверка домена, перечитывание после отказа): нетронутые поля показывают новые значения, введенное
   * человеком остается, вопрос «Выключить?» о прежнем блоге закрывается. refused: сервер отказал в нажатой кнопке.
   * Экран вокруг перечитываем, только если вводить не начали: он может показать другую карточку, и ввод бы пропал.
   */
  const accept = (v: BlogView, refused = false) => {
    const was = fieldsOf(shown.current);
    const old = shown.current;
    const now = fieldsOf(v);
    const f = form.current;
    shown.current = v;
    setView(v);
    if (f.host === was.host) setHost(now.host);
    if (f.description === was.description) setDescription(now.description);
    if (f.counter === was.counter) setCounter(now.counter);
    if (f.indexable === was.indexable) setIndexable(now.indexable);
    const settings = old !== null && old.version !== v.version;
    const other = settings || old?.ownership.verified !== v.ownership.verified;
    const edited = f.host !== was.host || f.description !== was.description || f.counter !== was.counter || f.indexable !== was.indexable;
    if (other) setConfirmOff(false);
    if (!edited && (refused || v.state !== "unverified" || other)) changed.current?.();
    if (refused) setChangedNote("refused");
    else if ((settings && edited) || (other && f.confirmOff)) setChangedNote("seen");
  };

  useEffect(() => {
    let alive = true;
    api.getBlog().then(
      (v) => alive && fill(v),
      (e) => alive && setError(blogErrorText(e)),
    );
    // Последняя проба сайта нужна только для инструкции под провайдера; нет пробы или сбой: общий текст.
    Promise.resolve()
      .then(() => api.getProbe())
      .then(
        (p) => alive && setProbe(p),
        () => undefined,
      );
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api]);

  // Пока экран открыт и домен не подтвержден, запись проверяется сама (Issue #499): раз в 15 секунд и не дольше 5 минут,
  // дальше это делает сервер по расписанию. Начинаем только после первой проверки (своей или серверной): ранний вопрос
  // о еще не добавленной записи открытые резолверы запоминают, и подтверждение задерживается. Поля настроек не трогаем;
  // отказ (частота, сеть) молча ждет следующего раза.
  const platformSite = view?.site_url ? platformOf(view.site_url) !== null : false;
  const [asked, setAsked] = useState(false);
  const watching =
    owner && !onlyIfEnabled && !platformSite && view?.state === "unverified" && Boolean(view.records) && busy === null &&
    (asked || Boolean(view.dns.checked_at));
  const lastAuto = useRef(0);
  const autoLeft = useRef(AUTO_CHECKS);
  useEffect(() => {
    autoLeft.current = AUTO_CHECKS;
  }, [view?.host]);
  useEffect(() => {
    if (!watching) return;
    let alive = true;
    let running = false;
    const timer = setInterval(() => {
      if (running || autoLeft.current <= 0 || document.visibilityState === "hidden") return;
      running = true;
      autoLeft.current -= 1;
      lastAuto.current = Date.now();
      api
        .checkBlog()
        .then(
          (v) => {
            if (!alive) return;
            accept(v);
          },
          () => undefined,
        )
        .finally(() => {
          running = false;
        });
    }, AUTO_CHECK_MS);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [api, watching]);

  // Кнопка и автопроверка делят предел частоты сервера. Если отказ вызван нашей же автопроверкой, человеку его не
  // показываем: ждем, пока предел пройдет, и проверяем за него.
  async function checkByButton(): Promise<BlogView> {
    setAsked(true);
    try {
      return await api.checkBlog(true);
    } catch (e) {
      const wait = lastAuto.current + CHECK_LIMIT_MS - Date.now();
      if (!(e instanceof ApiRequestError && e.code === "rate_limited") || wait <= 0) throw e;
      await new Promise((resolve) => setTimeout(resolve, wait));
      return api.checkBlog(true);
    }
  }

  async function run(name: string, call: () => Promise<BlogView>, done?: string) {
    setBusy(name);
    setError(null);
    setChangedNote(null);
    try {
      const v = await call();
      if (name === "check") accept(v);
      else {
        fill(v);
        onChange?.();
      }
      if (done) toast(done);
    } catch (e) {
      if (e instanceof ApiRequestError && e.code === "blog_changed") {
        setConfirmOff(false);
        try {
          accept(await api.getBlog(), true);
        } catch {
          setError(blogErrorText(e)); // перечитать не вышло: просим обновить страницу
        }
      } else if (name === "save" && e instanceof ApiRequestError && HOST_ERRORS.has(e.code)) {
        setHostError(blogErrorText(e));
        focusHost();
      } else setError(blogErrorText(e));
    } finally {
      setBusy(null);
    }
  }

  // Адрес платформы видно по адресу сайта и без пробы (у client.tilda.ws блог на поддомене невозможен); остальное только по пробе этого сайта.
  const platform = view?.site_url ? platformOf(view.site_url) : null;
  const access: ProviderAccess = platform ? { kind: "platform", platform } : view?.site_url && probeIsFor(probe, view.site_url) ? providerAccess(probe) : providerAccess(null);

  const siteDomain = domainOf(view?.site_url);
  const parsed = parseHostInput(host, siteDomain);
  function focusHost() {
    setEditHost(true);
    if (view?.configured && view.enabled) setSettingsOpen(true);
    // поле может появиться только после этого обновления: фокус и прокрутка следующим шагом
    setTimeout(() => {
      const el = hostRef.current;
      if (!el) return;
      el.focus();
      el.scrollIntoView?.({ block: "center", behavior: "smooth" });
    }, 0);
  }
  const active = Boolean(view?.configured && view.enabled);
  const save = () => {
    setHostTried(true);
    if (parsed.kind === "path" || parsed.kind === "root") {
      focusHost();
      return;
    }
    const clean = parsed.kind === "ok" ? parsed.host : host.trim();
    setHost(clean);
    const place = me.site?.blog_place ?? null;
    const answer = !onlyIfEnabled && (place === null || place === "path"); // нажатие «Подключить блог» и есть ответ «на поддомене»
    return run("save", async () => {
      const saved = await api.saveBlog({ host: clean, description, metrika_id: counter.trim() || null, indexable, ...(view?.version ? { version: view.version } : {}), ...(answer ? { place: "subdomain" as const } : {}), ...(active ? {} : { allow_counter: true as const }) });
      if (answer) void refreshQuiet();
      return saved;
    }, "Настройки блога сохранены");
  };
  const hostFull = parsed.kind === "ok" ? (parsed.host.includes(".") || !siteDomain ? parsed.host : `${parsed.host}.${siteDomain}`) : host;
  const hostHint =
    parsed.kind === "path"
      ? { text: `Адрес вида ${parsed.typed} сделать нельзя: блог выходит на отдельном адресе. Подойдет ${parsed.suggestion}.`, suggestion: parsed.suggestion }
      : parsed.kind === "root"
        ? { text: `Это адрес самого сайта, он остается за сайтом. Для блога нужно отдельное имя, например ${parsed.suggestion}.`, suggestion: parsed.suggestion }
        : null;
  const hostField = (
    <div className="field">
      <label htmlFor="blog-host">Адрес блога</label>
      <input
        id="blog-host"
        ref={hostRef}
        className="input"
        value={host}
        maxLength={253}
        placeholder={view?.suggested_host ?? "blog.ваш-сайт.ru"}
        aria-invalid={hostHint || hostError ? true : undefined}
        aria-describedby={hostHint || hostError ? "blog-host-note blog-host-help" : "blog-host-help"}
        onChange={(e) => {
          setHost(e.target.value);
          setHostError(null);
        }}
      />
      {(hostHint || hostError) && (
        <div id="blog-host-note" className="field-note warn small" role={hostTried || hostError ? "alert" : undefined}>
          <span>{hostHint ? hostHint.text : withContact(hostError)}</span>
          {hostHint && (
            <button
              type="button"
              className="btn sm"
              onClick={() => {
                setHost(hostHint.suggestion);
                setHostError(null);
                hostRef.current?.focus();
              }}
            >
              Подставить {hostHint.suggestion}
            </button>
          )}
        </div>
      )}
      <span id="blog-host-help" className="small muted">
        Например blog.{siteDomain ?? "ваш-сайт.ru"}. {active ? "Смена адреса сбрасывает подтверждение домена." : ""}
      </span>
    </div>
  );

  // Введенное, для которого на экране сейчас нет поля (блог выключили в другом окне), показываем текстом: не пропадет.
  const lost = changedNote && view && !active && description !== view.description ? description : null;
  const changedBanner = changedNote && view && (
    <Banner kind="warn">
      Пока экран был открыт, блог изменился: его настроили в другом окне или подтвердился домен. {changedNote === "refused" && "Поэтому ваше действие не выполнено. "}
      {active ? <>Сейчас блог на адресе <b>{view.host}</b>. Проверьте настройки и повторите, если это еще нужно.</> : "Сейчас блог выключен."}
      {lost && <> Ваше описание не сохранено: «{lost}».</>}
    </Banner>
  );

  if (onlyIfEnabled && !active) return changedBanner ? <section className="card stack">{changedBanner}</section> : null;

  // Остаток прежнего блога на поддомене, не подтвержденный: клиент ответил «в разделе сайта», блог статьям не мешает (публикатор
  // не ждет: спорит только работающий блог, state ready). Это не шаг и не ожидание: без статуса, без записей домена и без
  // задания для ИИ, свернутый пункт с одной кнопкой «Выключить блог». Данные блога не удаляются, выключение обратимо.
  if (onlyIfEnabled && view && view.state === "unverified") {
    return (
      <details className="card small" data-blog-leftover="">
        <summary>Дополнительно: блог на поддомене {view.host}</summary>
        <div className="stack" style={{ marginTop: 12 }}>
          {error && <Banner kind="crit">{error}</Banner>}
          {changedBanner}
          <p className="small muted" style={{ margin: 0 }}>
            Блог на поддомене начат, но не подключен и для статей не нужен: {past ? "их место сам сайт" : "вы ответили, что они выходят в разделе сайта"}. Записи домена добавлять не надо. Если блог на поддомене не нужен, выключите его.
          </p>
          {owner && !confirmOff && (
            <div className="row">
              <button className="btn" disabled={busy !== null} onClick={() => setConfirmOff(true)}>
                Выключить блог
              </button>
            </div>
          )}
          {owner && confirmOff && (
            <div className="stack">
              <p className="small muted">Заявка на блог снимется, имя освободится. Основной сайт и статьи {past ? "на нем" : "в разделе сайта"} не затрагиваются.</p>
              <div className="row">
                <button className="btn danger sm" disabled={busy !== null} onClick={() => void run("off", () => api.disableBlog(view), "Блог выключен")}>
                  {busy === "off" ? "Выключаем…" : "Да, выключить"}
                </button>
                <button className="btn sm" onClick={() => setConfirmOff(false)}>
                  Отмена
                </button>
              </div>
            </div>
          )}
          {!owner && <p className="small muted">Выключить блог может только владелец клиента.</p>}
        </div>
      </details>
    );
  }

  return (
    <section className="card stack" aria-labelledby="blog-h" data-blog-leftover={onlyIfEnabled ? "" : undefined}>
      <div className="panel-title">
        <h2 id="blog-h">Блог на вашем поддомене</h2>
        {view && <Badge tone={STATE[view.state].tone}>{STATE[view.state].label}</Badge>}
      </div>
      {onlyIfEnabled && view?.state === "ready" && (
        <Banner kind="warn">
          Вы ответили, что статьи выходят в разделе сайта, а блог на поддомене еще работает. Пока он работает, статьи ждут, чтобы одна статья не вышла на двух адресах. Выключите блог в «Настройках блога» ниже или поменяйте ответ.
        </Banner>
      )}
      {onlyIfEnabled && view?.state === "blocked" && (
        <Banner kind="warn">
          Вы ответили, что статьи выходят в разделе сайта, а блог на поддомене подтвержден, но с ошибками. Выключите блог в «Настройках блога» ниже или поменяйте ответ.
        </Banner>
      )}
      {error && <Banner kind="crit">{error}</Banner>}
      {changedBanner}
      {!view && !error && <p className="small muted">Загружаем…</p>}
      {view && (
        <>
          {!active && access.kind !== "platform" && <p className="small muted">Статьи будут выходить на отдельном адресе вашего сайта. Доступ к сайту и пароли не нужны.</p>}
          {!view.site_url && <Banner kind="warn">Сначала сохраните адрес сайта на первом шаге: поддомен блога должен принадлежать вашему сайту.</Banner>}
          {view.issues.map((i) => (
            <Banner key={i} kind="warn">{ISSUE[i] ?? `Нужно исправить настройки блога (код: ${i}).`}</Banner>
          ))}
          {!owner && <p className="small muted">Настройки блога меняет только владелец клиента.</p>}

          {/* Сайт на адресе платформы: своего домена нет, записи добавить негде, поэтому шагов нет. */}
          {access.kind === "platform" && <ProviderGuide access={access} />}

          {active && view.records && access.kind !== "platform" && (
            <DnsSteps view={view} access={access} owner={owner} busy={busy} past={past} onCheck={() => void run("check", checkByButton)} />
          )}

          {view.state === "disabled" && <Banner kind="info">Блог выключен. Чтобы подключить его снова, нажмите «Подключить блог» и добавьте записи заново.</Banner>}

          {owner && view.site_url && !active && access.kind !== "platform" && (
            <div className="stack">
              {!editHost && parsed.kind === "ok" && !hostError ? (
                <div className="row">
                  <span>
                    Адрес блога: <b>{hostFull}</b>
                  </span>
                  <button type="button" className="btn ghost sm" onClick={() => setEditHost(true)}>
                    Другой адрес
                  </button>
                </div>
              ) : (
                hostField
              )}
              <p className="small muted">Вместе с блогом вы разрешаете поставить на него счетчик Метрики сайта, чтобы посещения статей считались.</p>
              <div className="row">
                <button className="btn primary" disabled={busy !== null || !host.trim()} onClick={() => void save()}>
                  {busy === "save" ? "Подключаем…" : "Подключить блог"}
                </button>
              </div>
            </div>
          )}

          {owner && active && (
            <details className="small" open={settingsOpen} onToggle={(e) => setSettingsOpen((e.currentTarget as HTMLDetailsElement).open)}>
              <summary>Настройки блога</summary>
              <div className="stack" style={{ marginTop: 12 }}>
                {hostField}
                <div className="field">
                  <label htmlFor="blog-desc">Описание блога (до 160 знаков, необязательно)</label>
                  <input id="blog-desc" className="input" value={description} maxLength={160} onChange={(e) => setDescription(e.target.value)} />
                </div>
                <div className="field">
                  <label htmlFor="blog-counter">Номер счетчика Яндекс Метрики (необязательно)</label>
                  <input id="blog-counter" className="input" inputMode="numeric" value={counter} maxLength={12} onChange={(e) => setCounter(e.target.value)} />
                </div>
                <label className="check-row">
                  <input type="checkbox" checked={indexable} onChange={(e) => setIndexable(e.target.checked)} />
                  <span>Показывать блог поисковым системам</span>
                </label>
                <div className="row">
                  <button className="btn primary" disabled={busy !== null || !host.trim()} onClick={() => void save()}>
                    {busy === "save" ? "Сохраняем…" : "Сохранить"}
                  </button>
                  {!confirmOff && (
                    <button className="btn" disabled={busy !== null} onClick={() => setConfirmOff(true)}>
                      Выключить блог
                    </button>
                  )}
                </div>
                {confirmOff && (
                  <div className="stack">
                    <p className="small muted">Блог перестанет выкладываться, подтверждение домена снимется, имя освободится, страницы мы снимем с адреса при ближайшей выгрузке. Основной сайт и статьи на нем не затрагиваются.</p>
                    <div className="row">
                      <button className="btn danger sm" disabled={busy !== null} onClick={() => void run("off", () => api.disableBlog(view), "Блог выключен")}>
                        {busy === "off" ? "Выключаем…" : "Да, выключить"}
                      </button>
                      <button className="btn sm" onClick={() => setConfirmOff(false)}>
                        Отмена
                      </button>
                    </div>
                  </div>
                )}
              </div>
            </details>
          )}
        </>
      )}
    </section>
  );
}
