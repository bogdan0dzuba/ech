import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { BlogPlace, SiteProbe } from "../api/types";
import { useMe, useSession } from "../auth/session";
import { initialPathUrl, placeExamples, placeHint, placeSummary } from "../blogPlace";
import { errorText } from "../errors";
import { platformOf } from "../found";
import { isOwner } from "../roles";
import { BlogCard } from "./BlogCard";
import { withContact } from "../ui/contact";

/**
 * Вопрос «Где будут выходить статьи?» (решение 768). Сначала ответ клиента, потом шаги: поддомен по умолчанию не
 * предлагаем. Подсказка берется из последней проверки сайта (блог найден в разделе, на поддомене или не найден) и
 * только отмечает вариант: сохраняет его клиент. Ответ сохранен: короткая строка и «Изменить».
 */
export function BlogPlaceQuestion({ connected = false, wordpress = false }: { connected?: boolean; wordpress?: boolean } = {}) {
  const api = useApi();
  const me = useMe();
  const { refresh } = useSession();
  const owner = isOwner(me);
  const site = me.site;
  const saved = site?.blog_place ?? null;
  const [probe, setProbe] = useState<SiteProbe | null>(null);
  const [probeRead, setProbeRead] = useState(false);
  const hint = placeHint(probe, site?.url);
  const [choice, setChoice] = useState<BlogPlace | null>(saved);
  const [url, setUrl] = useState(initialPathUrl(site, null));
  const [editing, setEditing] = useState(saved === null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ex = placeExamples(site?.url);
  // у адреса платформы своего домена нет: поддомен не предлагаем (№1206)
  const platform = site ? platformOf(site.url) : null;
  // статьи выходят (или их канал уже подключен) по этому ответу: одно нажатие «Убрать ответ» остановило бы публикацию (№1206)
  const inUse = connected || Boolean(site?.tilda_connected || site?.repo_kept);

  // Ответ сменился в другом месте экрана («Подключить блог», GitHub): форма показывает сохраненное, а не прежнее.
  useEffect(() => {
    setChoice(saved);
    setEditing(saved === null);
  }, [saved]);

  useEffect(() => {
    let alive = true;
    api.getProbe().then(
      (p) => alive && (setProbe(p), setProbeRead(true)),
      () => alive && setProbeRead(true), // нет пробы: просто без подсказки
    );
    return () => {
      alive = false;
    };
  }, [api, site?.url]);

  // Подсказка пробы отмечает вариант, пока клиент сам ничего не выбрал и ответа нет (подсказка про чужой поддомен не отмечает).
  useEffect(() => {
    if (!probeRead || saved !== null || choice !== null || !hint) return;
    // отмечаем только найденный раздел; «блога не нашли» проба говорит и о сайтах без ссылки на блог, поэтому это сведение,
    // а не отметка (иначе один клик «Сохранить» снова вел бы к поддомену); блог на поддомене тоже только сведение
    if (hint.place === "path") {
      setChoice("path");
      if (!url && hint.url) setUrl(hint.url);
    }
  }, [probeRead, saved, choice, hint, url]);

  if (!site) return null;

  async function store(place: BlogPlace | null) {
    setBusy(true);
    setError(null);
    try {
      await api.saveBlogPlace(place, place === "path" ? url.trim() : null);
      await refresh();
      setEditing(false);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  // Место выбрал доступ WordPress: ответ про блог его не меняет, поэтому и не спрашиваем (№1206)
  if (wordpress && saved !== "path") {
    return (
      <p style={{ margin: 0 }} data-blog-place="wordpress">
        {connected ? "Статьи выходят" : "Место для статей"}: <b>{placeSummary(site, connected, true)}</b>
      </p>
    );
  }

  if (!editing && saved) {
    return (
      <div className="stack" style={{ gap: 6 }} data-blog-place="saved">
        <p style={{ margin: 0 }}>
          Статьи выходят: <b>{placeSummary(site, connected)}</b>
        </p>
        {owner && (
          <p style={{ margin: 0 }}>
            <button
              type="button"
              className="btn ghost sm"
              onClick={() => {
                setChoice(saved);
                setUrl(initialPathUrl(site, hint));
                setEditing(true);
              }}
            >
              Изменить
            </button>
            {!inUse && (
              <button type="button" className="btn ghost sm" disabled={busy} onClick={() => void store(null)}>
                Убрать ответ
              </button>
            )}
          </p>
        )}
        {error && (
          <p className="error-text" role="alert" style={{ margin: 0 }}>
            {withContact(error)}
          </p>
        )}
      </div>
    );
  }

  if (!owner) {
    return <p className="small muted" data-blog-place="member">Где будут выходить статьи, выбирает владелец кабинета. Пока он не ответил, шаги не показываем.</p>;
  }

  const hintNote =
    hint?.place === "path" && hint.url
      ? `Проверка сайта нашла раздел ${hint.url}: если статьи выходят там, оставьте первый вариант.`
      : hint?.place === "subdomain" && hint.url
        ? `Проверка сайта нашла блог на ${hint.url}. Публиковать в ваш собственный блог на поддомене мы пока не умеем. Выберите «На поддомене» или «Блога пока нет» и в карточке блога укажите свободное имя, например ${ex.subdomain.replace(/^blog\./, "news.")}: такой блог ведем мы.`
        : hint?.place === "none"
          ? "Проверка сайта не нашла ссылки на блог. Это не значит, что блога нет: выберите вариант сами."
          : null;

  return (
    <form
      className="stack"
      data-blog-place="ask"
      onSubmit={(e) => {
        e.preventDefault();
        if (choice) void store(choice);
      }}
    >
      <fieldset className="pick" style={{ border: 0, padding: 0, margin: 0 }}>
        <legend className="label" style={{ marginBottom: 8 }}>
          Где будут выходить статьи?
        </legend>
        <label>
          <input type="radio" name="blog-place" checked={choice === "path"} onChange={() => setChoice("path")} />
          <span>
            В разделе моего сайта
            <span className="sub"> · например {ex.path}</span>
          </span>
        </label>
        {(!platform || saved === "subdomain") && (
          <label>
            <input type="radio" name="blog-place" checked={choice === "subdomain"} onChange={() => setChoice("subdomain")} />
            <span>
              На поддомене
              <span className="sub">{platform ? " · понадобится свой домен" : ` · например ${ex.subdomain}, отдельный блог ведем мы`}</span>
            </span>
          </label>
        )}
        <label>
          <input type="radio" name="blog-place" checked={choice === "none"} onChange={() => setChoice("none")} />
          <span>
            Блога пока нет
            <span className="sub">{platform ? " · подключите, когда у сайта появится свой домен" : " · подскажем, как начать"}</span>
          </span>
        </label>
      </fieldset>
      {/* поле вне fieldset.pick: оформление вариантов (рамка у label) к нему не относится */}
      {choice === "path" && (
        <div className="stack" style={{ gap: 6 }}>
          <label className="label" htmlFor="blog-place-url">
            Адрес раздела, где выходят статьи
          </label>
          <input id="blog-place-url" className="input" inputMode="url" autoComplete="off" spellCheck={false} placeholder={ex.path} value={url} onChange={(e) => setUrl(e.target.value)} />
        </div>
      )}
      {hintNote && <p className="small muted" style={{ margin: 0 }}>{hintNote}</p>}
      {error && (
        <p className="error-text" role="alert" style={{ margin: 0 }}>
          {withContact(error)}
        </p>
      )}
      <div className="row">
        <button type="submit" className="btn primary" disabled={!choice || busy || (choice === "path" && !url.trim())}>
          {busy ? "Сохраняем…" : "Сохранить ответ"}
        </button>
        {saved && (
          <button type="button" className="btn ghost" onClick={() => setEditing(false)} disabled={busy}>
            Отмена
          </button>
        )}
      </div>
    </form>
  );
}

/**
 * «Настройки» у сайта не на WordPress: ответ «где выходят статьи» и, только если клиент выбрал поддомен или «блога нет»,
 * карточка блога на поддомене. Раздел сайта записей домена не требует, и карточку поддомена ему не показываем.
 */
export function BlogPlaceCard() {
  const me = useMe();
  const place = me.site?.blog_place ?? null;
  return (
    <>
      <section className="card stack" aria-labelledby="blog-place-h">
        <div className="panel-title">
          <h2 id="blog-place-h">Где выходят статьи</h2>
        </div>
        <BlogPlaceQuestion />
      </section>
      {(place === "subdomain" || place === "none") && <BlogCard />}
      {place === "path" && <BlogCard onlyIfEnabled />}
    </>
  );
}
