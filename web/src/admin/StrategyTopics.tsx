import { useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type AdminStrategyStep, type AdminStrategyTopics, type GenerationInputPreview, type TopicsInputPreview } from "../api/types";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, plural, useAsync } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeysModel";
import { saveBlob } from "./ledgerModel";
import { ActionError } from "./Totp";
import WebmasterQueries from "./WebmasterQueries";

/** Коды отказов загрузки набора тем (docs/STRATEGY.md, раздел 4) словами; номер темы и поле приходят от сервера. */
const CODES: Record<string, string> = {
  bad_body: "Неверный формат набора: разрешены только поля source, generator, brief_sha, topics",
  bad_source: "source должен быть manual или model",
  bad_value: "Неверное значение поля",
  no_topics: "В наборе нет тем",
  too_many: "Тем больше 200",
  too_large: "Набор больше 256 КБ",
  bad_topic: "Неверная тема: разрешены только cluster, query, intent, asset, reason, demand, pages, segment, service",
  bad_intent: "Намерение должно быть одним из: обучение, сравнение, покупка, навигация",
  required: "Поле обязательно",
  too_long: "Поле длиннее допустимого",
  bad_demand: "Неверный спрос: нужны count, month, checked_at, source wordstat и snapshot путь@sha256",
  bad_pages: "pages: список до 5 полных адресов страниц сайта (http или https, до 300 знаков)",
  bad_segment: "segment: все слова отрасли должны быть в запросе вместе с услугой, одна тема на отрасль",
  too_many_segments: "Страниц под отрасли в одном наборе не больше 8",
  bad_service: "service: только у темы с намерением «покупка» и без segment, одна тема на услугу",
  too_many_services: "Страниц услуг в одном наборе не больше 8",
  demand_from_model: "В наборе от модели спрос не принимается: число из Вордстата ставит доставка набора",
  brief_mismatch: "Набор сделан не по текущему облачному брифу клиента: brief_sha не совпал",
  rate_limited: "Слишком много загрузок за сутки",
  no_site: "У клиента не сохранен сайт",
  not_check: "Правило уже нашло для темы свою страницу или статью: «новую» здесь не поставить, можно только отказ",
  reason_required: "Для отказа напишите причину: ее увидит клиент",
  bad_decision: "Неверное решение",
  topic_not_found: "Темы нет в последней версии стратегии или в согласованном плане: клиенту нужно собрать стратегию заново",
  bad_ymyl: "Неверное значение ymyl: нет, медицина, право, финансы или безопасность",
  not_approved: "Нет согласованного плана: ymyl называется после согласования плана",
  reason_too_long: "Причина длиннее 500 знаков",
};

const YMYL_VALUES = ["нет", "медицина", "право", "финансы", "безопасность"];

const WHO: Record<string, string> = { admin: "команда Echo AI", client: "клиент", system: "система (сама)" };

/** Где на экране действие шага (PR #833): одно действие на шаг. */
const ACTION_HINT: Record<string, string> = {
  month_override: "Если нужно другое число статей: «Исключение из тарифа» в блоке «Тариф и объем» ниже.",
  topics_input: "Набор обычно приходит сам. Если его нет: в техническом разделе внизу «Выгрузить вход для набора тем» и передайте архив исполнителю; готовый JSON вставьте и нажмите «Загрузить набор».",
  review: "Решите по каждой теме в блоке «Темы «нужна проверка»» ниже.",
};

/** Отказы выгрузки для генерации (docs/STRATEGY.md, раздел 6б) словами; тексты те же, что у сервера. */
const GEN_CODES: Record<string, string> = {
  no_site: "У клиента не сохранен сайт: стратегии нет.",
  not_approved: "Нет согласованного плана: система согласует его при ближайшей передаче данных авторам, а если клиент согласует планы сам, план ждет его в кабинете.",
  site_changed: "План устарел: после согласования сменился адрес сайта. Нужна новая версия стратегии и согласование.",
  brief_changed: "План устарел: после согласования изменился облачный бриф. Нужна новая версия стратегии и согласование.",
  no_topics: "В плане нет тем для генерации (обновления страниц сайта и отклоненные клиентом темы не выгружаются).",
  slug_random: "Читаемое имя клиента (папка статей) из адреса сайта не назначить: адрес сайта без имени или все варианты заняты: переименуйте клиента вручную в списке клиентов.",
  public_client: "Это собственный клиент Echo AI: его папка лежит в публичном репозитории, а не в ech-content.",
  not_approved_brief: "Нет одобренного облачного брифа: владельцу проекта нужно подтвердить его в «О компании» (блок «Бриф для ИИ-автора»), при прежней анкете в «Брифе о компании».",
  no_brief: "У клиента нет брифа: облачный бриф не из чего собрать.",
  brief_stale: "Облачный бриф изменился после просмотра: откройте бриф клиента и одобрите новую версию.",
  stale: "План изменился после просмотра: откройте выгрузку заново и проверьте темы.",
  incomplete: "В облачном брифе не заполнены обязательные поля.",
  pii_found: "В облачном брифе найдены персональные данные: исправьте бриф и одобрите его снова.",
  deletion_pending: "По клиенту есть заявка на удаление данных: бриф за пределы России не выгружается.",
  super_admin_only: "Выгружать для генерации может только владелец платформы: в архиве облачный бриф.",
};

export function generationErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "ymyl_missing" || e.code === "ymyl_bad") {
      const n = e.data.index !== undefined ? ` (тема ${e.data.index + 1})` : "";
      return (e.code === "ymyl_missing" ? "Не удалось определить категорию. Откройте выгрузку заново" : "Неверное значение тематики") + `${n}.`;
    }
    if (GEN_CODES[e.code]) return GEN_CODES[e.code];
  }
  return strategyTopicsErrorText(e);
}

/** Отказы выгрузки входа набора тем (Issue #516), где текст отличается от выгрузки для генерации. */
const INPUT_CODES: Record<string, string> = {
  no_site: "У клиента не сохранен сайт: набор тем не для чего готовить.",
  public_client: "Для собственного клиента Echo AI вход пока не выгружается: его папка в публичном репозитории, списка страниц там нет. До выравнивания (Issue #440) набор тем Echo AI готовится вручную.",
  slug_random: "Читаемое имя клиента (папка в ech-content) из адреса сайта не назначить: адрес сайта без имени или все варианты заняты: переименуйте клиента вручную в списке клиентов.",
  brief_stale: "Облачный бриф изменился после просмотра: откройте выгрузку заново.",
  super_admin_only: "Выгружать вход может только владелец платформы: в архиве облачный бриф.",
};

export function topicsInputErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && INPUT_CODES[e.code]) return INPUT_CODES[e.code];
  return generationErrorText(e);
}

export function strategyTopicsErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && CODES[e.code]) {
    const where = [e.data.index !== undefined ? `тема ${e.data.index + 1}` : "", e.data.field ? `поле ${e.data.field}` : ""].filter(Boolean).join(", ");
    return where ? `${CODES[e.code]} (${where}).` : `${CODES[e.code]}.`;
  }
  return aiKeyErrorText(e);
}

/** Подготовка стратегии клиента по шагам (Issue #452, PR #833): шаги считает сервер, у каждого не больше одного действия;
 * служебное (brief_sha, JSON набора, выгрузки, запросы Яндекса) в свернутом техническом разделе. Раздел «Клиенты». */
export default function StrategyTopicsPanel({ clientId, name, onClose, onOpenBrief }: { clientId: string; name: string; onClose: () => void; onOpenBrief?: () => void }) {
  const api = useApi();
  const q = useAsync(() => api.getClientStrategyTopics(clientId), [api, clientId]);
  const [view, setView] = useState<AdminStrategyTopics | null>(null);
  const [text, setText] = useState("");
  const [month, setMonth] = useState<string | null>(null);
  const [monthReason, setMonthReason] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [gen, setGen] = useState<GenerationInputPreview | null>(null);
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [ymyl, setYmyl] = useState<Record<string, string>>({});
  const [input, setInput] = useState<TopicsInputPreview | null>(null);

  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем набор тем" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить набор тем" hint={strategyTopicsErrorText(q.error)} onRetry={q.retry} />;
  const v = view ?? q.data;
  const override = v.month_override;
  const monthValue = month ?? (override === null ? "" : String(override.articles));
  const reasonValue = monthReason ?? (override === null ? "" : override.reason);

  async function run(fn: () => Promise<AdminStrategyTopics>, ok: string) {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      setView(await fn());
      setDone(ok);
    } catch (e) {
      setError(strategyTopicsErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  function upload() {
    let body: unknown;
    try {
      body = JSON.parse(text);
    } catch {
      setError("Текст не разбирается как JSON.");
      return;
    }
    void run(() => api.importClientStrategyTopics(clientId, body), "Набор загружен. Клиент увидит темы после пересборки стратегии.");
  }

  function saveMonth() {
    const n = Number(monthValue);
    if (monthValue.trim() === "" || !Number.isInteger(n) || n < 1 || n > 60) {
      setError("Исключение из тарифа: целое число статей от 1 до 60.");
      return;
    }
    if (reasonValue.trim() === "") {
      setError("Исключение из тарифа требует причину.");
      return;
    }
    void run(() => api.setClientStrategyMonth(clientId, n, reasonValue.trim()), "Исключение сохранено.");
  }

  function clearMonth() {
    setMonth(null);
    setMonthReason(null);
    void run(() => api.setClientStrategyMonth(clientId, null), "Исключение снято: потолок берется из тарифа.");
  }

  async function openGeneration() {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const g = await api.getClientGenerationInput(clientId);
      setGen(g);
      setYmyl({});
    } catch (e) {
      setError(generationErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function downloadGeneration() {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      saveBlob(await api.exportClientGenerationInput(clientId, ymyl, gen?.plan_sha ?? ""), `content-${gen?.slug ?? "client"}.zip`);
      setDone("Архив скачан. Положите папку content/<slug>/ в ech-content PR-ом: бриф вне России записан в журнал копий.");
    } catch (e) {
      setError(generationErrorText(e));
      // план или бриф сменились после просмотра: старый plan_sha повторно не примут, просмотр читается заново
      if (e instanceof ApiRequestError && (e.code === "stale" || e.code === "brief_stale")) {
        setYmyl({});
        void openGeneration();
      }
    } finally {
      setBusy(false);
    }
  }

  async function openTopicsInput() {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      setInput(await api.getClientTopicsInput(clientId));
    } catch (e) {
      setError(topicsInputErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function downloadTopicsInput() {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      saveBlob(await api.exportClientTopicsInput(clientId, input?.brief.full_sha ?? ""), `topics-input-${input?.slug ?? "client"}.zip`);
      setDone("Архив скачан. Передайте его треду набора тем (docs/CONTENT-GENERATION.md, раздел 2б); его JSON загрузите в поле ниже.");
    } catch (e) {
      setError(topicsInputErrorText(e));
      // бриф сменился после просмотра: старый brief_sha повторно не примут, просмотр читается заново (текст ошибки остается)
      if (e instanceof ApiRequestError && e.code === "brief_stale") {
        try {
          setInput(await api.getClientTopicsInput(clientId));
        } catch {
          setInput(null);
        }
      }
    } finally {
      setBusy(false);
    }
  }

  function decide(key: string, decision: "new" | "refuse") {
    const reason = (reasons[key] ?? "").trim();
    void run(
      () => api.reviewClientStrategyTopic(clientId, key, decision, reason),
      "Решение сохранено. Клиент увидит его, когда заново соберет стратегию.",
    );
  }

  function setPlanYmyl(key: string, value: string) {
    void run(() => api.setClientStrategyYmyl(clientId, key, value === "" ? null : value), value === "" ? "Отметка снята." : "Отметка сохранена.");
  }

  function undecide(key: string) {
    void run(() => api.unreviewClientStrategyTopic(clientId, key), "Решение снято: тема вернулась к решению правила.");
  }

  const idx = v.review.pages;

  const cur = v.steps.find((x) => x.state === "current") ?? null;
  const tone = (x: AdminStrategyStep) => (x.state === "done" ? "ok" : x.state === "current" ? "warn" : undefined);

  return (
    <section className="card stack" aria-labelledby="st-title">
      <div className="panel-title">
        <h2 id="st-title">Стратегия: {name}</h2>
        {v.steps.length > 0 && (cur ? <Badge tone="warn">Сейчас: {cur.title}</Badge> : <Badge tone="ok">Все шаги пройдены</Badge>)}
      </div>
      <p className="small">Сайт: {v.site ?? "не сохранен"}.</p>
      <ol className="stack" data-testid="strategy-steps">
        {v.steps.map((x) => (
          <li key={x.key} data-step={x.key} data-state={x.state} aria-current={x.state === "current" ? "step" : undefined} className={x.state === "pending" ? "muted" : undefined}>
            <strong>{x.title}</strong> <Badge tone={tone(x)}>{x.state === "done" ? "готово" : x.state === "current" ? "сейчас" : "дальше"}</Badge>
            <div className="small">
              {x.text}
              {x.at && x.done ? ` (${fmtDate(x.at)})` : ""}
              {!x.done && x.who ? ` Кто делает: ${WHO[x.who]}.` : ""}
            </div>
            {x.state === "current" && x.action === "open_brief" && (
              <button className="btn primary sm" disabled={!onOpenBrief} onClick={onOpenBrief}>
                Открыть бриф клиента
              </button>
            )}
            {x.state === "current" && x.action && ACTION_HINT[x.action] && <div className="small muted">{ACTION_HINT[x.action]}</div>}
          </li>
        ))}
      </ol>
      <ActionError error={error} onReauthDone={() => setError(null)} />
      {done && <p className="small">{done}</p>}
      <div className="stack" data-testid="strategy-tariff">
        <h3>Тариф и объем</h3>
        <p className="small" data-testid="month-cap">
          Статей в месяц, не больше:{" "}
          {v.month_articles_source === "override" && `${v.month_articles}, исключение из тарифа`}
          {v.month_articles_source === "package" && `${v.month_articles}, из тарифа «${v.month_tariff?.title ?? ""}»`}
          {v.month_articles_source === "none" && (v.month_tariff ? `нет данных, тариф «${v.month_tariff.title}» начнется ${v.month_tariff.started_on}` : "нет данных, нет тарифа")}
          {v.month_articles_source === "override" && v.month_tariff && ` (по тарифу ${v.month_tariff.articles_per_month}${v.month_tariff.started ? "" : `, начнется ${v.month_tariff.started_on}`})`}
          {v.month_articles_source === "override" && override ? `; причина: ${override.reason}` : ""}.
        </p>
        {override?.legacy && (
          <p className="small muted" data-testid="month-legacy">
            {override.superseded
              ? `Число ${override.articles} перенесено из прежних настроек и не действует: тариф начался. Снимите его или задайте исключение с причиной.`
              : `Число ${override.articles} перенесено из прежних настроек: когда начнется тариф, оно перестанет действовать. Чтобы оно действовало поверх тарифа, сохраните его как исключение с причиной.`}
          </p>
        )}
        <details data-testid="month-override-form">
          <summary className="small">Исключение из тарифа (задает тот, кто назначает тарифы)</summary>
          <div className="row">
            <label className="small" htmlFor={`st-month-${clientId}`}>
              Исключение из тарифа: статей в месяц
            </label>
            <input id={`st-month-${clientId}`} inputMode="numeric" value={monthValue} maxLength={2} style={{ width: 64 }} onChange={(e) => setMonth(e.target.value)} />
            <label className="small" htmlFor={`st-month-reason-${clientId}`}>
              Причина исключения
            </label>
            <input id={`st-month-reason-${clientId}`} value={reasonValue} maxLength={500} onChange={(e) => setMonthReason(e.target.value)} />
            <button className="btn sm" disabled={busy} onClick={saveMonth}>
              Сохранить исключение
            </button>
            {override !== null && (
              <button className="btn sm" disabled={busy} onClick={clearMonth}>
                Снять исключение
              </button>
            )}
          </div>
        </details>
      </div>
      <div className="stack" data-testid="strategy-review">
        <h3>Темы «нужна проверка»</h3>
        <p className="small">
          Здесь темы, по которым система не решила сама, нужна ли новая статья: например, на сайте есть похожая страница или прочитаны не все страницы. Причина в таблице. По каждой нажмите «Новая статья» или «Отказ» с причиной, ее увидит клиент.
        </p>
        <p className="small muted">
          Страницы сайта:{" "}
          {idx
            ? idx.complete
              ? `прочитаны все, ${idx.read}`
              : idx.near
              ? `список почти полный, новые темы разрешены: прочитано ${idx.read} из ${idx.total}${idx.unreadable ? `, не ответили ${idx.unreadable}` : ""}${idx.lost ? ", на прочитанных страницах видны не все ссылки" : ""}`
              : `прочитано ${idx.read} из ${idx.total}${idx.unreadable ? `, не ответили ${idx.unreadable}` : ""}${idx.pending ? `, ждут чтения ${idx.pending}${idx.running ? " (читаем сейчас)" : ""}` : ""}${idx.lost ? ", на прочитанных страницах видны не все ссылки" : ""}`
            : "нет данных, план оптимизации сайта еще не запускался"}
          .
        </p>
        {v.review.version === null ? (
          <p className="small">Стратегия клиента еще не собиралась.</p>
        ) : v.review.topics.length === 0 ? (
          <p className="small">В версии {v.review.version} нет тем на проверку.</p>
        ) : (
          <div className="table-wrap cards-sm">
          <table className="t t-cards small">
            <thead>
              <tr>
                <th>Тема</th>
                <th>Почему система не решила</th>
                <th>Решение</th>
              </tr>
            </thead>
            <tbody>
              {v.review.topics.map((x) => (
                <tr key={x.key} data-review-topic={x.key}>
                  <td className="card-title" data-label="Тема">
                    {x.query}
                    <div className="muted">{x.cluster}</div>
                  </td>
                  <td className="wide" data-label="Почему система не решила">
                    {x.rule_decision === "check" ? x.decision_reason : "система решила сама, команда Echo AI поставила отказ"}
                    {x.nearest?.url && <div className="muted">похожая страница: {x.nearest.title ?? x.nearest.url}</div>}
                  </td>
                  <td className="wide" data-label="Решение">
                    {x.review ? (
                      <div className="stack">
                        <span>
                          {x.review.decision === "new" ? "Новая статья" : "Отказ"}
                          {x.review.reason ? `: ${x.review.reason}` : ""}
                        </span>
                        <button className="btn ghost sm" disabled={busy} onClick={() => undecide(x.key)}>
                          Снять решение
                        </button>
                      </div>
                    ) : (
                      <div className="stack">
                        <input
                          aria-label={`Причина: ${x.query}`}
                          placeholder="причина (для отказа обязательна)"
                          maxLength={500}
                          value={reasons[x.key] ?? ""}
                          onChange={(e) => setReasons({ ...reasons, [x.key]: e.target.value })}
                        />
                        <div className="row">
                          {x.rule_decision === "check" && (
                            <button className="btn sm" disabled={busy} onClick={() => decide(x.key, "new")}>
                              Новая статья
                            </button>
                          )}
                          <button className="btn ghost sm" disabled={busy || !(reasons[x.key] ?? "").trim()} onClick={() => decide(x.key, "refuse")}>
                            Отказ
                          </button>
                        </div>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        )}
      </div>
      {v.plan_topics.length > 0 && (
        <details className="stack" data-testid="strategy-ymyl">
          <summary>Темы с особыми требованиями</summary>
          <p className="small muted">
            По умолчанию особая тематика не указана. Если тема касается медицины, права, финансов или безопасности, отметьте ее по брифу клиента.
            Если план уже передан в работу, сообщите исполнителю об изменении.
          </p>
          <div className="stable-wrap">
          <table className="table small">
            <thead>
              <tr>
                <th>Тема плана</th>
                <th>Особая тематика</th>
              </tr>
            </thead>
            <tbody>
              {v.plan_topics.map((x) => (
                <tr key={x.key}>
                  <td>
                    {x.query}
                    {x.client_note && (
                      <div className="small muted" data-testid="client-note">
                        Комментарий клиента: {x.client_note}
                      </div>
                    )}
                  </td>
                  <td>
                    <select aria-label={`Тематика плана: ${x.query}`} disabled={busy} value={x.ymyl_source === "default" ? "" : x.ymyl ?? ""} onChange={(e) => setPlanYmyl(x.key, e.target.value)}>
                      <option value="">По умолчанию: нет</option>
                      {YMYL_VALUES.map((y) => (
                        <option key={y} value={y}>
                          {y}
                        </option>
                      ))}
                    </select>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        </details>
      )}
      <details className="stack" data-testid="strategy-tech">
        <summary>Технический раздел: диагностика и ручной обход</summary>
        <p className="small">
          Набор тем:{" "}
          {v.topic_set ? `${plural(v.topic_set.count, "тема", "темы", "тем")}, ${v.topic_set.source === "model" ? "от модели" : "ручной"}${v.topic_set.generator ? ` (${v.topic_set.generator})` : ""}, загружен ${fmtDate(v.topic_set.imported_at)}` : "не загружен"}.
        </p>
        <p className="small">
          Текущий brief_sha облачного брифа (ставится в набор): <code data-testid="brief-sha">{v.brief_sha || "нет данных"}</code>
        </p>
        <WebmasterQueries clientId={clientId} />
        <label className="small" htmlFor={`st-json-${clientId}`}>
          Набор тем в JSON (формат: docs/STRATEGY.md, раздел 4). Неверное поле отклоняет весь набор.
        </label>
        <textarea id={`st-json-${clientId}`} rows={8} value={text} onChange={(e) => setText(e.target.value)} spellCheck={false} />
        <div className="row">
          <button className="btn sm" disabled={busy || !text.trim()} onClick={upload}>
            Загрузить набор
          </button>
          <button className="btn sm" disabled={busy} onClick={() => void openTopicsInput()}>
            Выгрузить вход для набора тем
          </button>
          <button className="btn sm" disabled={busy} onClick={() => void openGeneration()}>
            Выгрузить для генерации
          </button>
        </div>
        {input && (
          <div className="stack" data-testid="topics-input">
            <h3>Вход для набора тем: {input.slug_auto ?? input.slug}</h3>
            {input.slug_auto && <p className="small">Папка клиента назначается автоматически из адреса сайта при выгрузке: {input.slug_auto}.</p>}
            {input.blocked && <Banner kind="warn">{input.blocked.message}</Banner>}
            <p className="small">
              В архиве: brief-public.md (облачный бриф уходит за пределы России, запись в журнал копий) и site-pages.tsv ({input.pages} страниц
              {input.pages === 0 ? ": списка страниц нет, сначала запустите план оптимизации, иначе темы получат «нужна проверка»" : ""}). Запросов Search Console и Яндекса в архиве нет.
            </p>
            <div className="row">
              <button className="btn primary sm" disabled={busy || input.blocked !== null} onClick={() => void downloadTopicsInput()}>
                Скачать вход
              </button>
            </div>
          </div>
        )}
        {gen && (
          <div className="stack" data-testid="generation-input">
            <h3>Вход генерации статей: {gen.slug_auto ?? gen.slug}</h3>
            {gen.slug_auto && <p className="small">Папка клиента назначается автоматически из адреса сайта при выгрузке: {gen.slug_auto}.</p>}
            {gen.blocked && <Banner kind="warn">{gen.blocked.message}</Banner>}
            {gen.topics.length > 0 && (
              <div className="stable-wrap">
              <table className="table small">
                <thead>
                  <tr>
                    <th>Запрос</th>
                    <th>slug</th>
                    <th>Решение</th>
                  </tr>
                </thead>
                <tbody>
                  {gen.topics.map((x) => (
                    <tr key={x.key}>
                      <td>{x.primary_query}</td>
                      <td>
                        <code>{x.slug}</code>
                      </td>
                      <td>{x.decision}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
            )}
            {gen.topics.length > 0 && (
              <details>
                <summary>Изменить категории для этой выгрузки</summary>
                <p className="small">Сохраненные отметки используются автоматически. Без отметки используется «нет».</p>
                {gen.topics.map((x) => (
                  <div key={x.key} className="row">
                    <label htmlFor={`export-ymyl-${x.key}`}>{x.primary_query}</label>
                    <select id={`export-ymyl-${x.key}`} value={ymyl[x.key] ?? ""} onChange={(e) => {
                      const next = { ...ymyl };
                      if (e.target.value) next[x.key] = e.target.value;
                      else delete next[x.key];
                      setYmyl(next);
                    }}>
                      <option value="">{x.ymyl && x.ymyl_source !== "default" ? `По плану: ${x.ymyl}` : "По умолчанию: нет"}</option>
                      {gen.ymyl_values.map((y) => <option key={y} value={y}>{y}</option>)}
                    </select>
                  </div>
                ))}
              </details>
            )}
            {gen.skipped.length > 0 && (
              <ul className="small">
                {gen.skipped.map((x) => (
                  <li key={x.key}>
                    Не выгружается: «{x.query}»: {x.reason}
                  </li>
                ))}
              </ul>
            )}
            <p className="small">В архиве: plan.tsv, site-pages.tsv ({gen.pages} страниц) и brief-public.md (облачный бриф уходит за пределы России, запись в журнал копий).</p>
            <div className="row">
              <button className="btn primary sm" disabled={busy || gen.blocked !== null} onClick={() => void downloadGeneration()}>
                Скачать архив
              </button>
            </div>
          </div>
        )}
      </details>
      <div className="row">
        <button className="btn ghost sm" disabled={busy} onClick={onClose}>
          Закрыть
        </button>
      </div>
    </section>
  );
}
