import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import type { DiscoverResponse, Engine, Me, SourceResult } from "../api/types";
import { useMe, useSession } from "../auth/session";
import { CONTACT_URL } from "../config";
import { checkSiteUrl } from "../domain/url";
import { beginConnect } from "../auth/login";
import { errorText, sourceErrorText } from "../errors";
import { isOwner } from "../roles";
import { accessGuideFor, ENGINE_LABEL, GUIDE, guideUrl } from "../guides";
import { yandex } from "../setup";
import { Badge, Banner, ErrorState, LoadingBlock, PageHead, toast } from "../ui/kit";

const STEPS = [
  { id: "site", title: "Сайт" },
  { id: "metrika", title: "Метрика" },
  { id: "webmaster", title: "Вебмастер" },
  { id: "access", title: "Доступ" },
  { id: "done", title: "Готово" },
] as const;
type StepId = (typeof STEPS)[number]["id"];

const ENGINES: Engine[] = ["wordpress", "tilda", "bitrix", "other", "unknown"];

function firstStep(me: Me): StepId {
  if (!me.site) return "site";
  if (!me.site.metrika_counter_id) return "metrika";
  if (!me.site.webmaster_host_id) return "webmaster";
  return "access";
}

const hostOf = (u: string) => u.replace(/^https?:\/\//, "").replace(/^www\./, "").replace(/\/.*$/, "").toLowerCase();

type DiscoverState = { status: "idle" } | { status: "loading" } | { status: "failed"; message: string } | { status: "ready"; data: DiscoverResponse };

/** Поиск счетчиков и сайтов на токене клиента. Запрашивается один раз на мастер, повтор по кнопке. */
function useDiscover(enabled: boolean) {
  const api = useApi();
  const [state, setState] = useState<DiscoverState>({ status: "idle" });
  const started = useRef(false);
  const run = useCallback(() => {
    setState({ status: "loading" });
    api.discover().then(
      (data) => setState({ status: "ready", data }),
      (e) => setState({ status: "failed", message: errorText(e) }),
    );
  }, [api]);
  useEffect(() => {
    if (enabled && !started.current) {
      started.current = true;
      run();
    }
  }, [enabled, run]);
  return { state, retry: run };
}

function Stepper({ current, done }: { current: StepId; done: Set<StepId> }) {
  return (
    <ol className="wiz-steps" aria-label="Шаги подключения">
      {STEPS.map((s) => (
        <li key={s.id} className={s.id === current ? "cur" : done.has(s.id) ? "done" : ""} aria-current={s.id === current ? "step" : undefined}>
          <span>{s.title}</span>
        </li>
      ))}
    </ol>
  );
}

function SourceBlock<T extends { id: string }>({
  result,
  title,
  none,
  render,
  value,
  onPick,
  disabledFor,
}: {
  result: SourceResult<T>;
  title: string;
  none: React.ReactNode;
  render: (x: T) => React.ReactNode;
  value: string | null;
  onPick: (id: string) => void;
  disabledFor?: (x: T) => boolean;
}) {
  if (result.status === "error") return <Banner kind="crit">{sourceErrorText(result.error)}</Banner>;
  if (result.status === "none") return <Banner kind="info">{none}</Banner>;
  return (
    <fieldset className="pick" style={{ border: 0, padding: 0, margin: 0 }}>
      <legend className="label" style={{ marginBottom: 8 }}>
        {title}
      </legend>
      {result.items.map((x) => (
        <label key={x.id}>
          <input type="radio" name={title} checked={value === x.id} disabled={disabledFor?.(x)} onChange={() => onPick(x.id)} />
          <span className="grow">{render(x)}</span>
        </label>
      ))}
    </fieldset>
  );
}

/** Не владелец видит состояние, но не меняет: подключение и сайт настраивает владелец клиента. */
export default function Connect() {
  const me = useMe();
  if (!isOwner(me)) {
    return (
      <>
        <PageHead title="Подключение" />
        <Banner kind="info">Подключение Яндекса и сайта настраивает владелец вашего клиента. Вам доступны остальные разделы.</Banner>
        <section className="card stack">
          <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
            <li>Сайт: {me.site ? me.site.url : "нет данных"}</li>
            <li>Метрика: {me.site?.metrika_counter_id ? `счетчик ${me.site.metrika_counter_id}` : "не подключена"}</li>
            <li>Вебмастер: {me.site?.webmaster_host_id ? "сайт выбран" : "не подключен"}</li>
          </ul>
        </section>
      </>
    );
  }
  return <ConnectWizard />;
}

function ConnectWizard() {
  const api = useApi();
  const me = useMe();
  const { refresh } = useSession();
  const nav = useNavigate();
  const [params, setParams] = useSearchParams();
  const asked = params.get("step") as StepId | null;
  const wanted: StepId = asked && STEPS.some((s) => s.id === asked) ? asked : firstStep(me);
  // Без сохраненного сайта дальше первого шага идти некуда: сохранять нечего.
  const step: StepId = !me.site ? "site" : wanted;
  const go = (s: StepId) => setParams({ step: s }, { replace: false });

  const ya = yandex(me);
  const yaOk = ya?.status === "connected";
  const { state: disc, retry } = useDiscover(yaOk && (step === "metrika" || step === "webmaster"));

  const [url, setUrl] = useState(me.site?.url ?? "");
  const [engine, setEngine] = useState<Engine | null>(me.site?.engine ?? null);
  const [urlError, setUrlError] = useState<string | null>(null);
  const [counter, setCounter] = useState<string | null>(me.site?.metrika_counter_id ?? null);
  const [host, setHost] = useState<string | null>(me.site?.webmaster_host_id ?? null);
  const [busy, setBusy] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  const done = new Set<StepId>();
  if (me.site) done.add("site");
  if (me.site?.metrika_counter_id) done.add("metrika");
  if (me.site?.webmaster_host_id) done.add("webmaster");

  async function save(next: { url?: string; engine?: Engine; counter?: string | null; host?: string | null }, to: StepId) {
    setBusy(true);
    setSaveError(null);
    try {
      await api.saveSite({
        url: next.url ?? me.site?.url ?? "",
        engine: next.engine ?? me.site?.engine ?? "unknown",
        metrika_counter_id: next.counter !== undefined ? next.counter : (me.site?.metrika_counter_id ?? null),
        webmaster_host_id: next.host !== undefined ? next.host : (me.site?.webmaster_host_id ?? null),
      });
      await refresh();
      go(to);
    } catch (e) {
      setSaveError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  function submitSite(e: React.FormEvent) {
    e.preventDefault();
    const c = checkSiteUrl(url);
    if (!c.ok) {
      setUrlError(c.message);
      return;
    }
    if (!engine) {
      setUrlError("Выберите, на чем сделан сайт. Если не знаете, так и отметьте.");
      return;
    }
    setUrlError(null);
    void save({ url: c.url, engine }, "metrika");
  }

  const siteHost = me.site ? hostOf(me.site.url) : "";

  return (
    <>
      <PageHead title="Подключение" sub="Пять коротких шагов. Пароли в кабинет не вводятся, доступ к Яндексу только на чтение." />
      <div className="wizard">
        <Stepper current={step} done={done} />

        {!yaOk && step !== "site" && step !== "access" && step !== "done" && (
          <Banner kind="warn">
            Доступ к Яндексу сейчас не действует ({ya ? (ya.status === "revoked" ? "отозван" : "нужно действие или ошибка") : "не подключен"}).{" "}
            <button className="btn sm" style={{ marginLeft: 6 }} onClick={() => void beginConnect(api).catch((e) => setSaveError(errorText(e)))}>
              Подключить Яндекс
            </button>
          </Banner>
        )}

        {step === "site" && (
          <form className="card stack" onSubmit={submitSite} noValidate aria-labelledby="s1">
            <h2 id="s1" style={{ fontSize: 18 }}>
              Ваш сайт
            </h2>
            <div className="field">
              <label htmlFor="site-url">Адрес сайта</label>
              <input id="site-url" className={`input ${urlError ? "invalid" : ""}`} inputMode="url" autoComplete="url" placeholder="company.ru" value={url} onChange={(e) => setUrl(e.target.value)} aria-invalid={Boolean(urlError)} aria-describedby={urlError ? "site-err" : undefined} />
            </div>
            <fieldset className="pick" style={{ border: 0, padding: 0, margin: 0 }}>
              <legend className="label" style={{ marginBottom: 8 }}>
                На чем сделан сайт
              </legend>
              {ENGINES.map((en) => (
                <label key={en}>
                  <input type="radio" name="engine" checked={engine === en} onChange={() => setEngine(en)} />
                  <span>
                    {ENGINE_LABEL[en]}
                    {en === "unknown" && <span className="sub"> · подскажем, как узнать</span>}
                  </span>
                </label>
              ))}
            </fieldset>
            <p className="hint">Движок нужен, чтобы показать правильную инструкцию доступа. WordPress, Тильда, Битрикс и другие системы, на которых работает сайт.</p>
            {urlError && (
              <p id="site-err" className="error-text" role="alert">
                {urlError}
              </p>
            )}
            {saveError && <Banner kind="crit">{saveError}</Banner>}
            <div className="row">
              <button className="btn primary" type="submit" disabled={busy}>
                {busy ? "Сохраняем…" : "Дальше"}
              </button>
            </div>
          </form>
        )}

        {step === "metrika" && (
          <section className="card stack" aria-labelledby="s2">
            <h2 id="s2" style={{ fontSize: 18 }}>
              Яндекс Метрика
            </h2>
            {disc.status === "loading" && <LoadingBlock rows={2} label="Ищем счетчики на вашем аккаунте" />}
            {disc.status === "failed" && <ErrorState title="Не удалось найти счетчики" hint={disc.message} onRetry={retry} />}
            {disc.status === "ready" && (
              <>
                <SourceBlock
                  result={disc.data.metrika}
                  title="Счетчики на вашем аккаунте"
                  none={
                    <>
                      Счетчиков на этом Яндекс-аккаунте нет. <Link to={guideUrl(GUIDE.metrikaCreate)}>Как создать и поставить счетчик</Link>. Если Метрика на другом аккаунте,{" "}
                      <Link to={guideUrl(GUIDE.foreignAccount)}>что делать</Link>.
                    </>
                  }
                  value={counter}
                  onPick={setCounter}
                  render={(c) => (
                    <>
                      <b>{c.name}</b> <span className="mono xs muted">№ {c.id}</span>
                      <div className="sub">{c.site}</div>
                      {(c.suggested ?? (siteHost !== "" && hostOf(c.site) === siteHost)) && <Badge tone="ok">Совпадает с вашим сайтом</Badge>}
                    </>
                  )}
                />
                {disc.data.metrika.status === "error" && (
                  <div className="row">
                    <button className="btn" onClick={retry}>
                      Повторить поиск
                    </button>
                  </div>
                )}
              </>
            )}
            {saveError && <Banner kind="crit">{saveError}</Banner>}
            <div className="row">
              <button className="btn primary" disabled={busy || !counter} onClick={() => void save({ counter }, "webmaster")}>
                {busy ? "Сохраняем…" : "Дальше"}
              </button>
              <button className="btn ghost" onClick={() => go("webmaster")}>
                Пропустить, подключу позже
              </button>
              <button className="btn ghost" onClick={() => go("site")}>
                Назад
              </button>
            </div>
            <p className="hint">Без Метрики мы не увидим посещаемость и заявки. Так и покажем: «нет данных», а не ноль.</p>
          </section>
        )}

        {step === "webmaster" && (
          <section className="card stack" aria-labelledby="s3">
            <h2 id="s3" style={{ fontSize: 18 }}>
              Яндекс Вебмастер
            </h2>
            {disc.status === "loading" && <LoadingBlock rows={2} label="Ищем сайты в Вебмастере" />}
            {disc.status === "failed" && <ErrorState title="Не удалось найти сайты" hint={disc.message} onRetry={retry} />}
            {disc.status === "ready" && (
              <>
                <SourceBlock
                  result={disc.data.webmaster}
                  title="Сайты в Вебмастере"
                  none={
                    <>
                      В Вебмастере на этом аккаунте сайтов нет. <Link to={guideUrl(GUIDE.webmasterVerify)}>Как добавить сайт и подтвердить права</Link>.
                    </>
                  }
                  value={host}
                  onPick={setHost}
                  disabledFor={(h) => !h.verified}
                  render={(h) => (
                    <>
                      <b>{h.url.replace(/^https?:\/\//, "")}</b>{" "}
                      {h.verified ? <Badge tone="ok">Права подтверждены</Badge> : <Badge tone="warn">Права не подтверждены</Badge>}
                      {(h.suggested ?? (siteHost !== "" && hostOf(h.url) === siteHost)) && <Badge tone="ok">Совпадает с вашим сайтом</Badge>}
                      {!h.verified && (
                        <div className="sub">
                          Выбрать нельзя, пока не подтверждены права. <Link to={guideUrl(GUIDE.webmasterVerify)}>Как подтвердить</Link>
                        </div>
                      )}
                    </>
                  )}
                />
                {disc.data.webmaster.status === "error" && (
                  <div className="row">
                    <button className="btn" onClick={retry}>
                      Повторить поиск
                    </button>
                  </div>
                )}
              </>
            )}
            {saveError && <Banner kind="crit">{saveError}</Banner>}
            <div className="row">
              <button className="btn primary" disabled={busy || !host} onClick={() => void save({ host }, "access")}>
                {busy ? "Сохраняем…" : "Дальше"}
              </button>
              <button className="btn ghost" onClick={() => go("access")}>
                Пропустить, подключу позже
              </button>
              <button className="btn ghost" onClick={() => go("metrika")}>
                Назад
              </button>
            </div>
          </section>
        )}

        {step === "access" && <AccessStep engine={me.site?.engine ?? null} onNext={() => go("done")} onBack={() => go("webmaster")} />}

        {step === "done" && (
          <section className="card stack" aria-labelledby="s5">
            <h2 id="s5" style={{ fontSize: 18 }}>
              Подключение сохранено
            </h2>
            <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
              <li>Сайт: {me.site ? me.site.url : "нет данных"}</li>
              <li>Метрика: {me.site?.metrika_counter_id ? `счетчик ${me.site.metrika_counter_id}` : "не подключена"}</li>
              <li>Вебмастер: {me.site?.webmaster_host_id ? "сайт выбран" : "не подключен"}</li>
            </ul>
            <div className="row">
              <button
                className="btn primary"
                onClick={() => {
                  toast("Дальше: бриф о компании");
                  nav("/brief");
                }}
              >
                Заполнить бриф
              </button>
              <Link className="btn ghost" to="/">
                На обзор
              </Link>
            </div>
          </section>
        )}
      </div>
    </>
  );
}

function AccessStep({ engine, onNext, onBack }: { engine: Engine | null; onNext: () => void; onBack: () => void }) {
  const guide = engine ? accessGuideFor(engine) : null;
  return (
    <section className="card stack" aria-labelledby="s4">
      <h2 id="s4" style={{ fontSize: 18 }}>
        Доступ к сайту для публикации
      </h2>
      <p className="muted">
        Чтобы публиковать утвержденные вами статьи, нам нужен доступ к блогу сайта. <b>Пароли сюда не вводятся</b>: инструкция покажет, как выдать ограниченный доступ в самой системе сайта.
      </p>
      {guide ? (
        <p>
          <Link className="btn" to={guideUrl(guide)}>
            {engine === "other" ? "Инструкция: блог на поддомене" : `Инструкция для ${engine ? ENGINE_LABEL[engine] : ""}`}
          </Link>
          {engine === "other" && (
            <>
              {" "}
              Название поддомена и адрес для DNS мы пришлем:{" "}
              <a href={CONTACT_URL} target="_blank" rel="noopener noreferrer">
                напишите нам
              </a>
              .
            </>
          )}
        </p>
      ) : (
        <Banner kind="info">
          {engine === "unknown" ? "Для вашего случая готовой инструкции нет. " : "Сначала укажите движок сайта на первом шаге. "}
          <a href={CONTACT_URL} target="_blank" rel="noopener noreferrer">
            Напишите нам
          </a>
          , подскажем, как выдать доступ.
        </Banner>
      )}
      <p className="hint">Кабинет пока не проверяет, выдан ли доступ: этот шаг отмечается у нас вручную.</p>
      <div className="row">
        <button className="btn primary" onClick={onNext}>
          Понятно, дальше
        </button>
        <button className="btn ghost" onClick={onBack}>
          Назад
        </button>
      </div>
    </section>
  );
}
