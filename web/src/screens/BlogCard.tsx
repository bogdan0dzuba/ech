import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { BlogRecord, BlogView, SiteProbe } from "../api/types";
import { blogErrorText } from "../errors";
import { isOwner } from "../roles";
import { useMe } from "../auth/session";
import { Badge, Banner, fmtDate, plural, toast } from "../ui/kit";
import { platformOf, providerAccess, type ProviderAccess } from "../found";
import { probeIsFor } from "../wizard";
import { ProviderGuide } from "./ProviderGuide";
import { PROVIDERS } from "../providers";
import { blogAiTask, guideRecords, ROW_PROBLEMS, rowHint, rowState, zoneFor } from "../dnsGuide";
import { CopyForAi } from "./CopyForAi";
import { DnsRecordCard } from "./DnsRecordCard";

const STATE: Record<BlogView["state"], { label: string; tone?: "ok" | "warn" | "crit" }> = {
  not_configured: { label: "Не подключен" },
  disabled: { label: "Выключен" },
  unverified: { label: "Ждет подтверждения домена", tone: "warn" },
  blocked: { label: "Нужно исправить", tone: "crit" },
  ready: { label: "Домен подтвержден", tone: "ok" },
};

/** Что не так с записями домена, словами; технические названия только в скобках «для специалиста». Незнакомый код показываем как есть, без догадок. */
const PROBLEM: Record<string, string> = {
  a_missing: "У адреса блога нет нужной записи: добавьте ее по таблице выше.",
  a_wrong: "Запись указывает не на наш сервер (или есть лишние адреса). Оставьте только то, что в таблице.",
  aaaa_present: "У адреса блога есть лишняя запись, из-за нее защищенное соединение не выпустится. Удалите ее (для специалиста: запись AAAA, адрес IPv6) или напишите нам, если без нее нельзя.",
  cname_present: "У адреса блога есть другая запись, ее нужно удалить: вместо нее нужно то, что в таблице (для специалиста: запись CNAME на другое имя).",
  cname_target_missing: "Ваша запись добавлена верно, но с нашей стороны адрес еще не готов. Ничего менять не нужно: напишите нам, мы исправим.",
  cname_target_wrong: "Ваша запись добавлена верно, но наше имя пока указывает на другой адрес. Ничего менять не нужно: напишите нам, мы исправим.",
  target_caa_blocks: "С нашей стороны пока не готов выпуск защищенного соединения. Ничего менять не нужно: напишите нам, мы исправим.",
  caa_blocks: "Ваш домен не разрешает выпуск защищенного соединения для блога. Разрешите это там, где управляется домен, или напишите нам (для специалиста: записи CAA должны разрешать letsencrypt.org).",
};

const ISSUE: Record<string, string> = {
  site_mismatch: "Адрес сайта изменили, и это имя больше не его поддомен. Верните адрес сайта или выберите новое имя поддомена.",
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

function StepHead({ n, children }: { n: number; children: string }) {
  return (
    <div className="step-head">
      <span className="step-num" aria-hidden="true">
        {n}
      </span>
      <b>{children}</b>
    </div>
  );
}

/**
 * Три шага с записями домена (Issue #669): где открыть, что добавить (поля как в панели, короткое и полное имя, состояние
 * у каждой записи), как проверить и что делать, если не вышло. Сверху блок «Скопировать для ИИ» с тем же содержимым
 * текстом-заданием. Значения только из ответа API; проверка DNS только по кнопке.
 */
function DnsSteps({ view, access, owner, busy, onCheck }: { view: BlogView; access: ProviderAccess; owner: boolean; busy: string | null; onCheck: () => void }) {
  const wanted = wantedRows(view);
  const zone = zoneFor(view.host, access.kind === "provider" ? access.zone : null, view.site_url);
  const rows = guideRecords(wanted.rows, zone);
  const spare = wanted.spare && view.records ? guideRecords([view.records.a, view.records.txt], zone) : null;
  const cloudflare = access.kind === "provider" && access.provider === "cloudflare";
  const states = rows.map((r) => rowState(view, r.key));
  const found = states.filter((s) => s === "found").length;
  const ready = view.state === "ready";
  const checked = Boolean(view.dns.checked_at);
  const other = view.dns.problems.filter((p) => !ROW_PROBLEMS.has(p));
  const trouble = checked && !ready && (states.some((s) => s !== "found") || other.length > 0);
  const n = rows.length;
  const aiText = blogAiTask({ host: view.host ?? rows[0]?.full ?? "", zone, rows, spare, provider: access.kind === "provider" ? PROVIDERS[access.provider].name : null });

  return (
    <div className="stack">
      {!ready && <CopyForAi text={aiText} />}
      <ol className="steps">
        <li className="step">
          <StepHead n={1}>Откройте настройки домена</StepHead>
          <ProviderGuide
            access={access}
            recordCount={n}
            fallback={
              <p className="small" style={{ margin: 0 }}>
                Зайдите в личный кабинет компании, где настроен ваш домен: часто это там, где вы его покупали, или хостинг сайта. Найдите раздел с записями домена (обычно он называется «DNS», «Управление зоной» или «Записи») и нажмите «Добавить запись».
              </p>
            }
          />
        </li>
        <li className="step">
          <StepHead n={2}>{n === 1 ? "Добавьте одну запись" : `Добавьте ${plural(n, "запись", "записи", "записей")}`}</StepHead>
          <p className="small muted" style={{ margin: 0 }}>
            Заполните поля так же, как они названы в панели: «Тип», «Имя», «Значение». Значения переносите кнопкой «Копировать». Остальные записи домена не меняйте: сайт и почта продолжат работать как раньше.
          </p>
          {rows.map((r, i) => (
            <DnsRecordCard key={r.key} rec={r} n={i + 1} total={n} zone={zone} state={states[i]} hint={rowHint(states[i], r, zone, view.dns.problems)} cloudflare={cloudflare} />
          ))}
          {spare && (
            <details className="small" data-spare>
              <summary>Панель не дает добавить такую запись? Запасной вариант</summary>
              <div className="stack" style={{ marginTop: 10 }}>
                <p style={{ margin: 0 }}>Вместо нее добавьте две записи ниже. Тогда первую запись не добавляйте: у имени блога не должно быть других записей.</p>
                {spare.map((r, i) => (
                  <DnsRecordCard key={r.key} rec={r} n={i + 1} total={spare.length} zone={zone} cloudflare={cloudflare} />
                ))}
              </div>
            </details>
          )}
        </li>
        <li className="step">
          <StepHead n={3}>Проверьте</StepHead>
          {!ready && (
            <p className="small muted" style={{ margin: 0 }}>
              Нажмите «Проверить запись». У каждой записи выше появится отметка: «найдена», «не найдена» или что исправить. Когда {n === 1 ? "запись найдена" : "все записи найдены"}, вверху карточки появится «Домен подтвержден». Изменения доходят от нескольких минут до суток.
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
          {checked && view.dns.status === null && (
            <Banner kind="warn">Проверка не получила ответа. Это не значит, что записи неверны: повторите через пару минут. Изменения доходят от нескольких минут до суток.</Banner>
          )}
          {other.map((p) => (
            <Banner key={p} kind="warn">
              {PROBLEM[p] ?? `Замечание по записям домена (код: ${p}).`}
            </Banner>
          ))}
          {ready && (
            <Banner kind="info">
              Домен подтвержден. Страницы блога по адресу https://{view.host}/ выкладываем мы, по мере выхода согласованных вами статей; отдельных действий от вас не нужно. Добавьте на основной сайт ссылку «Блог».
            </Banner>
          )}
          {trouble && (
            <div className="stack small" data-trouble>
              <b>Если не получилось</b>
              <ul className="stack" style={{ margin: 0, paddingLeft: 18 }}>
                <li>Подождите 15-30 минут и нажмите «Проверить запись» снова: изменения доходят до суток.</li>
                <li>Сверьте имя. Если панель сама дописывает ваш домен в конце, вводите короткое имя, иначе домен окажется в имени дважды.</li>
                <li>Значение вставляйте целиком кнопкой «Копировать», без пробелов в начале и в конце.</li>
                {(cloudflare || access.kind !== "provider") && <li>Если домен в Cloudflare: облако у записи адреса должно быть серым, а не оранжевым.</li>}
                <li>Не выходит: нажмите «Скопировать для ИИ» вверху и отправьте задание ИИ-ассистенту или тому, кто ведет ваш сайт. Или напишите нам.</li>
              </ul>
            </div>
          )}
        </li>
      </ol>
      <details className="small muted">
        <summary>Подробнее для специалиста</summary>
        {n === 1 ? (
          <p>
            Запись CNAME ведет имя блога на наше имя, в котором есть ваш личный код: она же доказывает, что домен ваш (чужой код мы не принимаем, без своего блог и сертификат не подключаются). Значение пишется с точкой в конце; если панель просит без точки, уберите ее. Других записей у этого имени быть не должно, а записи CAA вашего домена должны разрешать letsencrypt.org. Остальные записи домена не трогайте. Подробнее: инструкция «Создайте поддомен для блога».
          </p>
        ) : (
          <p>
            Запись A ведет имя блога на наш сервер. Запись TXT доказывает, что домен ваш: без нее мы блог не подключаем и сертификат не выпускаем. У этого имени не должно быть других записей (AAAA, CNAME), записи CAA должны разрешать letsencrypt.org. Остальные записи домена не трогайте. Проверка смотрит ответы публичных резолверов 1.1.1.1 и 8.8.8.8. Подробнее: инструкция «Создайте поддомен для блога».
          </p>
        )}
      </details>
    </div>
  );
}

/**
 * Блог на поддомене клиента (Issue #323): имя, записи домена, подтверждение владения доменом. Для сайтов, куда мы не можем
 * публиковать по API (Тильда, Битрикс и др.). Состояние читается из нашей базы, DNS проверяется только по кнопке.
 * Нет данных = «нет данных»: проверка, на которую DNS не ответил, не считается ни успехом, ни отказом.
 */
export function BlogCard() {
  const api = useApi();
  const owner = isOwner(useMe());
  const [view, setView] = useState<BlogView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [host, setHost] = useState("");
  const [description, setDescription] = useState("");
  const [counter, setCounter] = useState("");
  const [indexable, setIndexable] = useState(true);
  const [confirmOff, setConfirmOff] = useState(false);
  const [probe, setProbe] = useState<SiteProbe | null>(null);

  const fill = (v: BlogView) => {
    setView(v);
    if (v.configured) {
      setHost(v.host ?? "");
      setDescription(v.description);
      setCounter(v.metrika_id ?? "");
      setIndexable(v.indexable);
    } else if (!host) setHost(v.suggested_host ?? "");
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

  async function run(name: string, call: () => Promise<BlogView>, done?: string) {
    setBusy(name);
    setError(null);
    try {
      fill(await call());
      setConfirmOff(false);
      if (done) toast(done);
    } catch (e) {
      setError(blogErrorText(e));
    } finally {
      setBusy(null);
    }
  }

  // Адрес платформы видно по адресу сайта и без пробы (у client.tilda.ws блог на поддомене невозможен); остальное только по пробе этого сайта.
  const platform = view?.site_url ? platformOf(view.site_url) : null;
  const access: ProviderAccess = platform ? { kind: "platform", platform } : view?.site_url && probeIsFor(probe, view.site_url) ? providerAccess(probe) : providerAccess(null);

  const save = () => run("save", () => api.saveBlog({ host, description, metrika_id: counter.trim() || null, indexable }), "Настройки блога сохранены");

  return (
    <section className="card stack" aria-labelledby="blog-h">
      <div className="panel-title">
        <h2 id="blog-h">Блог на вашем поддомене</h2>
        {view && <Badge tone={STATE[view.state].tone}>{STATE[view.state].label}</Badge>}
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      {!view && !error && <p className="small muted">Загружаем…</p>}
      {view && (
        <>
          <p className="small muted">
            Для сайтов на Тильде, Битриксе и других движках, куда мы не можем публиковать сами: статьи выходят на отдельном адресе вида blog.ваш-сайт.ru, страницы раздаем мы. Доступ в ваш сайт не нужен. Статьи выходят только после вашего согласования.
          </p>
          {!view.site_url && <Banner kind="warn">Сначала сохраните адрес сайта на первом шаге: поддомен блога должен принадлежать вашему сайту.</Banner>}
          {view.issues.map((i) => (
            <Banner key={i} kind="warn">{ISSUE[i] ?? `Нужно исправить настройки блога (код: ${i}).`}</Banner>
          ))}
          {!owner && <p className="small muted">Настройки блога меняет только владелец клиента.</p>}

          {/* Сайт на адресе платформы: своего домена нет, записи добавить негде, поэтому шагов и таблицы нет. */}
          {access.kind === "platform" && <ProviderGuide access={access} />}

          {view.configured && view.enabled && view.records && access.kind !== "platform" && (
            <DnsSteps view={view} access={access} owner={owner} busy={busy} onCheck={() => void run("check", () => api.checkBlog())} />
          )}

          {view.state === "disabled" && <Banner kind="info">Блог выключен: имя поддомена освобождено, подтверждение домена снято. Чтобы подключить блог снова, сохраните настройки и подтвердите домен заново.</Banner>}

          {owner && view.site_url && (access.kind !== "platform" || view.configured) && (
            <div className="stack">
              <b>{view.configured && view.enabled ? "Настройки блога" : "Подключить блог"}</b>
              <div className="field">
                <label htmlFor="blog-host">Имя поддомена</label>
                <input id="blog-host" className="input" value={host} maxLength={253} placeholder={view.suggested_host ?? "blog.ваш-сайт.ru"} onChange={(e) => setHost(e.target.value)} />
                <span className="small muted">Одно слово (например blog) или полное имя. Смена имени сбрасывает подтверждение домена.</span>
              </div>
              <div className="field">
                <label htmlFor="blog-desc">Описание блога (до 160 знаков, необязательно)</label>
                <input id="blog-desc" className="input" value={description} maxLength={160} onChange={(e) => setDescription(e.target.value)} />
              </div>
              <div className="field">
                <label htmlFor="blog-counter">Номер счетчика Яндекс Метрики (необязательно)</label>
                <input id="blog-counter" className="input" inputMode="numeric" value={counter} maxLength={12} onChange={(e) => setCounter(e.target.value)} />
                <span className="small muted">Запись действий посетителей (Вебвизор) мы не включаем.</span>
              </div>
              <label className="check-row">
                <input type="checkbox" checked={indexable} onChange={(e) => setIndexable(e.target.checked)} />
                <span>Показывать блог поисковым системам</span>
              </label>
              <div className="row">
                <button className="btn primary" disabled={busy !== null || !host.trim()} onClick={() => void save()}>
                  {busy === "save" ? "Сохраняем…" : view.configured && view.enabled ? "Сохранить" : "Подключить блог"}
                </button>
                {view.configured && view.enabled && !confirmOff && (
                  <button className="btn" disabled={busy !== null} onClick={() => setConfirmOff(true)}>Выключить блог</button>
                )}
              </div>
              {confirmOff && (
                <div className="stack">
                  <p className="small muted">Блог перестанет выкладываться, подтверждение домена снимется, имя освободится, страницы мы снимем с адреса при ближайшей выгрузке. Основной сайт и статьи на нем не затрагиваются.</p>
                  <div className="row">
                    <button className="btn danger sm" disabled={busy !== null} onClick={() => void run("off", () => api.disableBlog(), "Блог выключен")}>
                      {busy === "off" ? "Выключаем…" : "Да, выключить"}
                    </button>
                    <button className="btn sm" onClick={() => setConfirmOff(false)}>Отмена</button>
                  </div>
                </div>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
