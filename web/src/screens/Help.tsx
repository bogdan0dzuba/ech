import { useState } from "react";
import { useApi } from "../api/context";
import { Link, useSearchParams } from "react-router-dom";
import { useMe } from "../auth/session";
import { isTeam } from "../roles";
import { CONTACT_URL } from "../config";
import { badgeOf, firstOpenService, publishKind, serviceViews, useSkipped } from "../connections";
import { setupMatters } from "../setupLead";
import { attentionFor, buildHelpMessage, nextConnectUrl, resolveTopic, TOPICS, type HelpLink } from "../help";
import { GUIDE, guideUrl } from "../guides";
import { Banner, PageHead, toast } from "../ui/kit";
import { useLoadable } from "./Connections";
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
  const [note, setNote] = useState("");
  const message = buildHelpMessage({ me, skipped, topic, from, note, extras, now: openedAt });

  async function onCopy() {
    toast((await copyText(message)) ? "Сообщение скопировано. Отправьте его нам любым способом со страницы контактов." : "Не удалось скопировать: выделите текст в окне и скопируйте сами.");
  }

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
        <h2 id="help-topic" style={{ fontSize: 20 }}>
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
        <h2 id="help-write" style={{ fontSize: 18 }}>
          Написать нам
        </h2>
        <p className="small">
          Ниже готовое сообщение: в нем уже есть страница, адрес сайта и состояние подключений.
        </p>
        <div className="field">
          <label htmlFor="help-note">Что не получается</label>
          <textarea id="help-note" className="input" rows={3} maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Своими словами: что вы делали и что увидели" />
        </div>
        <div className="field">
          <label htmlFor="help-msg">Сообщение, которое вы отправите</label>
          <textarea id="help-msg" className="input help-msg" rows={10} readOnly value={message} />
        </div>
        <Banner kind="info">
          Пароли, ключи и коды из писем в сообщение не вставляйте и нам не присылайте: они нам не нужны. Что нельзя передавать, написано в <Link to={guideUrl(GUIDE.neverShare)}>отдельной инструкции</Link>.
        </Banner>
        <div className="row">
          <button className="btn primary" onClick={() => void onCopy()}>
            Скопировать сообщение
          </button>
          <a className="btn" href={CONTACT_URL} target="_blank" rel="noopener noreferrer">
            Открыть контакты (новая вкладка)
          </a>
        </div>
      </section>

      <section className="card stack" aria-labelledby="help-all">
        <h2 id="help-all" style={{ fontSize: 18 }}>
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
