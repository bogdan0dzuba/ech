import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { BlogRecord, BlogView, SiteProbe } from "../api/types";
import { blogErrorText } from "../errors";
import { isOwner } from "../roles";
import { useMe } from "../auth/session";
import { Badge, Banner, fmtDate, toast } from "../ui/kit";
import { platformOf, providerAccess, type ProviderAccess } from "../found";
import { probeIsFor } from "../wizard";
import { CopyButton, ProviderGuide } from "./ProviderGuide";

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

function RecordRow({ rec }: { rec: { type: string; name: string; value: string } }) {
  return (
    <tr>
      <td className="mono small">{rec.type}</td>
      <td className="mono small" style={{ overflowWrap: "anywhere" }}>
        <span>{rec.name}</span> <CopyButton value={rec.name} what={`имя записи ${rec.type}`} />
      </td>
      <td className="mono small" style={{ overflowWrap: "anywhere" }}>
        <span>{rec.value}</span> <CopyButton value={rec.value} what={`значение записи ${rec.type}`} />
      </td>
    </tr>
  );
}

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

  const wanted = wantedRows(view ?? ({ records: null } as unknown as BlogView));
  const one = wanted.rows.length === 1;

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
            <div className="stack">
              <b>{access.kind === "provider" ? "Что сделать" : "Что сделать, три шага"}</b>
              <ProviderGuide
                access={access}
                recordCount={wanted.rows.length}
                fallback={
                  <ol className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
                    <li>Откройте управление вашим доменом там, где вы его оформили или продлеваете.</li>
                    <li>{one ? "Добавьте запись из таблицы ниже." : "Добавьте две записи из таблицы ниже."} Значения копируйте целиком, остальное в домене не меняйте.</li>
                    <li>Вернитесь сюда и нажмите «Проверить запись». Изменения доходят от нескольких минут до суток.</li>
                  </ol>
                }
              />
              {access.kind === "provider" && <p className="small" style={{ margin: 0 }}>Значения для записей в таблице ниже, у каждого есть кнопка «Копировать». Потом вернитесь сюда и нажмите «Проверить запись».</p>}
              <div style={{ overflowX: "auto" }}>
                <table className="small" style={{ width: "100%" }}>
                  <thead>
                    <tr>
                      <th align="left">Тип</th>
                      <th align="left">Имя</th>
                      <th align="left">Значение</th>
                    </tr>
                  </thead>
                  <tbody>
                    {wanted.rows.map((r) => (
                      <RecordRow key={r.type} rec={r} />
                    ))}
                  </tbody>
                </table>
              </div>
              <details className="small muted">
                <summary>Подробнее для специалиста</summary>
                {one ? (
                  <p>
                    Запись CNAME ведет имя блога на наше имя, в котором есть ваш личный код: она же доказывает, что домен ваш (чужой код мы не принимаем, без своего блог и сертификат не подключаются). Значение пишется с точкой в конце; если панель просит без точки, уберите ее. Других записей у этого имени быть не должно, а записи CAA вашего домена должны разрешать letsencrypt.org. Остальные записи домена не трогайте. Подробнее: инструкция «Создайте поддомен для блога».
                  </p>
                ) : (
                  <p>
                    Запись A ведет имя блога на наш сервер. Запись TXT доказывает, что домен ваш: без нее мы блог не подключаем и сертификат не выпускаем. У этого имени не должно быть других записей (AAAA, CNAME), записи CAA должны разрешать letsencrypt.org. Остальные записи домена не трогайте. Подробнее: инструкция «Создайте поддомен для блога».
                  </p>
                )}
                {wanted.spare && view.records && (
                  <>
                    <p>
                      Если у вашего домена нельзя добавить запись CNAME к этому имени, вместо нее добавьте две записи: A и TXT (тогда запись CNAME не нужна, у имени не должно быть записей CNAME и AAAA).
                    </p>
                    <div style={{ overflowX: "auto" }}>
                      <table className="small" style={{ width: "100%" }}>
                        <tbody>
                          <RecordRow rec={view.records.a} />
                          <RecordRow rec={view.records.txt} />
                        </tbody>
                      </table>
                    </div>
                  </>
                )}
              </details>
              <div className="row">
                <button className="btn primary" disabled={busy !== null || !owner} onClick={() => void run("check", () => api.checkBlog())}>
                  {busy === "check" ? "Проверяем запись…" : "Проверить запись"}
                </button>
                <span className="small muted">
                  {view.dns.checked_at ? `Проверено: ${fmtDate(view.dns.checked_at)}` : "Еще не проверяли"}
                </span>
              </div>
              <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
                <li>
                  Подтверждение, что домен ваш:{" "}
                  {view.ownership.verified ? (
                    <Badge tone="ok">подтверждено {fmtDate(view.ownership.verified_at)}</Badge>
                  ) : view.dns.checked_at ? (
                    <Badge tone="warn">нужная запись не найдена</Badge>
                  ) : (
                    <Badge plain>нет данных</Badge>
                  )}
                </li>
                <li>
                  Адрес блога:{" "}
                  {view.dns.status === "ok" ? <Badge tone="ok">в порядке</Badge> : view.dns.status === "problem" ? <Badge tone="crit">есть замечания</Badge> : <Badge plain>нет данных</Badge>}
                </li>
              </ul>
              {view.dns.checked_at && view.dns.status === null && (
                <Banner kind="warn">Проверка не получила ответа. Это не значит, что записи неверны: повторите через пару минут. Изменения доходят от нескольких минут до суток.</Banner>
              )}
              {view.dns.problems.map((p) => (
                <Banner key={p} kind="warn">{PROBLEM[p] ?? `Замечание по записям домена (код: ${p}).`}</Banner>
              ))}
              {view.state === "ready" && (
                <Banner kind="info">
                  Домен подтвержден. Страницы блога по адресу https://{view.host}/ выкладываем мы, по мере выхода согласованных вами статей; отдельных действий от вас не нужно. Добавьте на основной сайт ссылку «Блог».
                </Banner>
              )}
            </div>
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
