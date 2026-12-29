import { useState } from "react";
import { useApi } from "../api/context";
import { Link, useSearchParams } from "react-router-dom";
import { useMe } from "../auth/session";
import { placeOf } from "../lastError";
import { isTeam, readOnly } from "../roles";
import { SUPPORT_EMAIL } from "../config";
import { badgeOf, firstOpenService, publishKind, serviceViews, useSkipped } from "../connections";
import { setupMatters } from "../setupLead";
import { attentionFor, buildHelpMessage, nextConnectUrl, resolveTopic, TOPICS, type HelpLink } from "../help";
import { guideUrl } from "../guides";
import { Banner, PageHead, toast } from "../ui/kit";
import { useLoadable } from "./Connections";
import { HelpForm, WriteByMail } from "./HelpAsk";
import { withContact } from "../ui/contact";

/** Ссылка помощи: инструкция или страница кабинета (внутри приложения) либо страница сервиса (новая вкладка, только https). */
function LinkItem({ l }: { l: HelpLink }) {
  if (l.guide) return <Link to={guideUrl(l.guide)}>{l.label}</Link>;
  if (l.to) return <Link to={l.to}>{l.label}</Link>;
  if (l.href) {
    return (
      <a href={l.href} target="_blank" rel="noopener noreferrer">
        {l.label} (откроется в новой вкладке)
      </a>
    );
  }
  return <span>{l.label}</span>;
}

/** Копирование: если браузер не дал доступ к буферу, честно говорим об этом и оставляем текст выделяемым. */
async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

/** Отправить отсюда не вышло: то же сообщение с адресом сайта и состоянием подключений, чтобы послать его письмом. */
function ReadyMessage({ text }: { text: string }) {
  async function onCopy() {
    toast((await copyText(text)) ? "Сообщение скопировано. Отправьте его нам на " + SUPPORT_EMAIL + "." : "Не удалось скопировать: выделите текст в окне и скопируйте сами.");
  }
  return (
    <div className="stack">
      <div className="field">
        <label htmlFor="help-msg">Готовое сообщение для письма</label>
        <textarea id="help-msg" className="input help-msg" rows={10} readOnly value={text} />
      </div>
      <div className="row">
        <button type="button" className="btn" onClick={() => void onCopy()}>
          Скопировать сообщение
        </button>
        <WriteByMail />
      </div>
    </div>
  );
}

export default function Help() {
  const me = useMe();
  const api = useApi();
  const [params] = useSearchParams();
  const { topic, from } = resolveTopic(params, me.site?.engine, me.site?.blog_place, me.site?.repo_kept);
  const skipped = useSkipped(me.client.id);
  // Состояние доступа к сайту и блога дает только сервер, как на экране «Подключения»: без ответа это «загружаем» или «нет данных».
  const kind = publishKind(me.site?.engine, me.site?.blog_place, me.site?.repo_kept);
  const wordpress = useLoadable(() => api.getWordPressAccess(), Boolean(me.site) && kind === "wordpress");
  const repo = useLoadable(() => api.getRepoAccess(), Boolean(me.site) && kind === "repo");
  const blog = useLoadable(() => api.getBlog(), Boolean(me.site) && kind === "blog");
  const setupOn = setupMatters(me);
  const setup = useLoadable(() => api.getSiteSetup(), setupOn);
  const extras = { wordpress, repo, blog, setup: setupOn ? setup : undefined };
  const views = serviceViews(me, skipped, extras);
  const [openedAt] = useState(() => new Date());
  const attention = attentionFor(topic, views);
  const back = from ? `${from.pathname}${from.search}` : "/";
  const nextId = firstOpenService(views);
  const nextUrl = views.find((v) => v.id === nextId)?.lead?.to ?? nextConnectUrl(nextId);
  // «План оптимизации» и правки сайта ведет команда: клиент увидит эту подсказку, только открыв помощь с самого экрана правок
  const others = TOPICS.filter((t) => t.id !== topic.id && (t.id !== "sitework" || isTeam(me)));

  return (
    <>
      <PageHead title="Помощь">
        <Link className="btn sm" to={back}>
          {from ? "Вернуться" : "На обзор"}
        </Link>
      </PageHead>

      <section className="card stack" aria-labelledby="help-topic">
        <h2 id="help-topic">
          {topic.title}
        </h2>
        {attention.length > 0 && (
          <Banner kind="warn">
            <b>Сейчас у вас:</b>{" "}
            {attention.map((v) => `${v.title}: ${badgeOf(v).label.toLowerCase()}${v.note ? ` (${v.note})` : ""}`).join("; ")}.
          </Banner>
        )}
        <div>
          <h3 className="help-h">Что нужно сделать</h3>
          <p>{topic.what}</p>
        </div>
        <div>
          <h3 className="help-h">Зачем это нужно</h3>
          <p>{topic.why}</p>
        </div>
        <div>
          <h3 className="help-h">Куда нажать</h3>
          <ol className="help-steps">
            {topic.steps.map((s) => (
              <li key={s}>{s}</li>
            ))}
          </ol>
        </div>
        {topic.access && (
          <div>
            <h3 className="help-h">Какие доступы нужны</h3>
            <p>{topic.access}</p>
          </div>
        )}
        <div>
          <h3 className="help-h">Если не получилось</h3>
          <div className="help-qs">
            {topic.problems.map((p) => (
              <details key={p.q} className="help-q">
                <summary>{p.q}</summary>
                <p>{withContact(p.a)}</p>
                {p.link && (
                  <p>
                    <LinkItem l={p.link} />
                  </p>
                )}
              </details>
            ))}
          </div>
        </div>
        <div>
          <h3 className="help-h">Что дальше</h3>
          <p>{topic.next}</p>
        </div>
        {(topic.open || topic.links.length > 0) && (
          <div className="stack">
            {topic.open && (
              <div className="row">
                <Link className="btn primary" to={topic.open.to}>
                  {topic.open.label}
                </Link>
                {topic.id === "start" && (
                  <Link className="btn" to={nextUrl}>
                    Продолжить с того места, где остановились
                  </Link>
                )}
              </div>
            )}
            {topic.links.length > 0 && (
              <ul className="help-links">
                {topic.links.map((l) => (
                  <li key={l.label}>
                    <LinkItem l={l} />
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </section>

      <section className="card stack" aria-labelledby="help-write">
        <h2 id="help-write">
          Написать нам
        </h2>
        {readOnly(me) ? <p className="small muted">Кабинет открыт на просмотр: отправить обращение может только клиент.</p> : <HelpForm topic={topic.id} place={from ? placeOf(from.pathname, from.search) : "/help"} fallback={(note) => <ReadyMessage text={buildHelpMessage({ me, skipped, topic, from, note, extras, now: openedAt })} />} />}
      </section>

      <section className="card stack" aria-labelledby="help-all">
        <h2 id="help-all">
          Другие подсказки
        </h2>
        <ul className="help-links">
          {others.map((t) => (
            <li key={t.id}>
              <Link to={`/help?topic=${t.id}${from ? `&from=${encodeURIComponent(back)}` : ""}`}>{t.title}</Link>
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}
