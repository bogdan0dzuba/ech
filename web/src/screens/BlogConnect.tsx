import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import type { PublishConnection, PublishHandoff, SiteProbe } from "../api/types";
import { useMe, useSession } from "../auth/session";
import { bestMethod, blogAddress, checkNote, connectContext, effectiveEngine, hasAutoConnect, leadText, statusView, type Tone } from "../blogConnect";
import { placeHint } from "../blogPlace";
import { agentConnectPrompt, developerSpec, handoffLink, selfSteps } from "../connectPrompts";
import { githubChoosePending } from "../connectReturn";
import { errorText } from "../errors";
import { isOwner } from "../roles";
import { Badge, toast, type Tone as BadgeTone } from "../ui/kit";
import { BlogCard } from "./BlogCard";
import { BlogPlaceQuestion } from "./BlogPlace";
import { RepoAccess } from "./RepoAccess";
import { WordPressAccess } from "./WordPressAccess";

type Panel = "auto" | "agent" | "developer" | null;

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
export function BlogConnect({ onLater }: { onLater?: () => void }) {
  const api = useApi();
  const me = useMe();
  const { refresh } = useSession();
  const [params] = useSearchParams();
  const owner = isOwner(me);
  const site = me.site;
  const [probe, setProbe] = useState<SiteProbe | null>(null);
  const [pc, setPc] = useState<PublishConnection | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [panel, setPanel] = useState<Panel>(null);
  const [copied, setCopied] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const load = useCallback(() => {
    let alive = true;
    api.getPublishConnection().then(
      (r) => alive && (setPc(r), setLoadError(null)),
      (e) => alive && setLoadError(errorText(e)),
    );
    return () => {
      alive = false;
    };
  }, [api]);

  useEffect(() => {
    let alive = true;
    api.getProbe().then(
      (p) => alive && setProbe(p),
      () => undefined, // нет пробы: просто без подсказки
    );
    return () => {
      alive = false;
    };
  }, [api]);

  // статус перечитываем при каждой смене данных сайта (сохранили ответ, доступ, движок)
  useEffect(load, [load, me.site]);

  const method = bestMethod(site ?? null, probe);
  // возврат с GitHub или WordPress: блок способа сразу открыт, иначе выбор репозитория или итог спрятаны
  useEffect(() => {
    if ((method === "github_app" && githubChoosePending()) || (method === "wordpress" && params.get("wordpress"))) setPanel("auto");
  }, [method, params]);

  if (!site) return null;

  const addr = blogAddress(site, probe);
  const ctx = connectContext(site, probe, window.location.origin);
  const view = pc ? statusView(pc) : null;
  const connected = pc?.state === "connected" || pc?.state === "team_pending";

  async function run(key: string, fn: () => Promise<void>) {
    setBusy(key);
    setError(null);
    setNote(null);
    try {
      await fn();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  }

  const handoff = (mode: PublishHandoff) => api.setPublishHandoff(mode).then(setPc);

  // «Подключить автоматически»: найденный пробой раздел и распознанный движок сохраняем сами (нажатие и есть согласие клиента)
  const auto = () =>
    run("auto", async () => {
      const cur = me.site!;
      const engine = effectiveEngine(cur, probe);
      const hint = placeHint(probe, cur.url);
      let changed = false;
      if (method === "github_app" && engine === "static" && cur.engine !== "static") {
        await api.saveSite({ url: cur.url, engine: "static", metrika_counter_id: cur.metrika_counter_id, webmaster_host_id: cur.webmaster_host_id });
        changed = true;
      }
      if ((method === "github_app" || method === "wordpress") && !cur.blog_place && hint?.place === "path" && hint.url) {
        await api.saveBlogPlace("path", hint.url);
        changed = true;
      }
      if (method === "subdomain" && !cur.blog_place) {
        await api.saveBlogPlace("none", null);
        changed = true;
      }
      if (changed) await refresh();
      setPanel("auto");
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

  const check = () =>
    run("check", async () => {
      const r = await api.checkPublishConnection();
      setPc(r);
      setNote(checkNote(r));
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
      {loadError && <p className="error-text" role="alert" style={{ margin: 0 }}>{loadError}</p>}
      {view && view.text && <p style={{ margin: 0 }} data-status-text>{view.text}</p>}
      {!connected && pc && pc.state !== "developer_pending" && <p className="muted" style={{ margin: 0 }}>{leadText(method, Boolean(addr?.found))}</p>}

      {owner && !connected && panel === "auto" && (
        <p style={{ margin: 0 }}>
          <button type="button" className="btn ghost sm" onClick={() => setPanel(null)}>
            Выбрать другой способ
          </button>
        </p>
      )}
      {owner && !connected && panel !== "auto" && (
        <div className="row" style={{ flexWrap: "wrap" }} data-blog-actions>
          {hasAutoConnect(method) && (
            <button type="button" className="btn primary" disabled={busy !== null} onClick={() => void auto()}>
              {busy === "auto" ? "Готовим…" : "Подключить автоматически"}
            </button>
          )}
          <button type="button" className={hasAutoConnect(method) ? "btn" : "btn primary"} disabled={busy !== null} onClick={() => void toAgent()}>
            Передать задачу ИИ-агенту
          </button>
          <button type="button" className="btn" disabled={busy !== null} onClick={() => void toDeveloper()}>
            Инструкция для разработчика
          </button>
          <button type="button" className="btn ghost" disabled={busy !== null} onClick={() => void later()}>
            Подключить позже
          </button>
        </div>
      )}
      {panel === "auto" && <AutoPanel method={method} />}
      {panel === "agent" && (
        <div className="ai-task" data-handoff-panel="agent">
          <b>{copied ? "Задание скопировано" : "Скопируйте задание вручную"}</b>
          <span className="small muted">Вставьте его в чат с вашим ИИ-агентом (ChatGPT, Claude, Cursor и др.). Агент сам изучит сайт и подготовит подключение, паролей в задании нет. Когда он закончит, нажмите «Проверить подключение».</span>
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
          <span className="small muted">Отправьте ее разработчику текстом или ссылкой. Паролей в ней нет. Когда он закончит, нажмите «Проверить подключение».</span>
          {!copied && <SentButton busy={busy !== null} onClick={() => run("developer", async () => { await handoff("developer"); setCopied(true); })} />}
          <div className="row">
            <button type="button" className="btn sm" onClick={() => void copy(handoffLink(window.location.origin, ctx, "dev"), "Ссылка скопирована: отправьте ее разработчику")}>
              Скопировать ссылку
            </button>
          </div>
          <details open={!copied}>
            <summary className="small">Показать инструкцию</summary>
            <pre className="ai-task-text mono small">{developerSpec(ctx)}</pre>
          </details>
        </div>
      )}

      {owner && (
        <div className="row">
          <button type="button" className={connected ? "btn" : "btn ghost"} disabled={busy !== null} onClick={() => void check()}>
            {busy === "check" ? "Проверяем…" : "Проверить подключение"}
          </button>
        </div>
      )}
      {!owner && <p className="small muted" style={{ margin: 0 }}>Подключает блог владелец кабинета.</p>}
      {note && <p className="small" role="status" style={{ margin: 0 }}>{note}</p>}
      {error && <p className="error-text" role="alert" style={{ margin: 0 }}>{error}</p>}

      <details data-blog-more>
        <summary className="small">Другие способы и настройки</summary>
        <div className="stack" style={{ marginTop: 12 }}>
          {owner && !connected && (
            <div className="stack" style={{ gap: 4 }}>
              <b className="small">Как подключить самому</b>
              <ol className="small" style={{ margin: 0, paddingLeft: 20 }}>
                {selfSteps(ctx).map((s) => (
                  <li key={s}>{s}</li>
                ))}
              </ol>
            </div>
          )}
          <BlogPlaceQuestion />
          {(panel !== "auto" || method !== "github_app") && <RepoAccess hideWhenNone={method !== "github_app"} />}
          {(panel !== "auto" || method !== "wordpress") && site.engine === "wordpress" && <WordPressAccess />}
          {site.blog_place === "path" && <BlogCard onlyIfEnabled />}
          {(panel !== "auto" || method !== "subdomain") && (site.blog_place === "subdomain" || site.blog_place === "none") && <BlogCard />}
          {pc?.state === "manual" && (
            <p className="small muted" style={{ margin: 0 }}>
              Пока подключения нет, утвержденную статью на сайт ставите вы: откройте статью, блок «Публикация статьи», и вставьте адрес страницы. Мы сверим, что он на вашем сайте.
            </p>
          )}
        </div>
      </details>
    </section>
  );
}

/** Блок «Подключить автоматически»: только выбранный способ. */
function AutoPanel({ method }: { method: ReturnType<typeof bestMethod> }) {
  if (method === "github_app") return <RepoAccess />;
  if (method === "wordpress") return <WordPressAccess />;
  if (method === "subdomain") return <BlogCard />;
  return null;
}

/**
 * Одна строка на экране «Статьи» (поручение владельца 18.12.2026): пока блог не подключен, честно говорим, что статьи сами не
 * выйдут, и ведем на экран «Подключение блога». Подключено или настраиваем мы: строки нет. Ошибка загрузки: строки нет
 * (статус не выдумываем).
 */
export function BlogStatusLine() {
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
  if (!me.site || !pc || pc.state === "connected" || pc.state === "team_pending") return null;
  const view = statusView(pc);
  return (
    <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }} data-blog-status-line={pc.state}>
      <span className="small">
        <Badge tone={BADGE[view.tone]}>{view.title}</Badge>{" "}
        {pc.state === "manual" ? "Статьи на сайт ставите вы." : "Пока блог не подключен, статьи на сайте сами не выйдут."}
      </span>
      <Link className="btn sm" to="/connect?step=access">
        Подключить блог
      </Link>
    </div>
  );
}
