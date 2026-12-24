import { useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type GithubAppChoice, type RepoAccess as Access } from "../api/types";
import { githubAppErrorText } from "../errors";
import { APP_CONSENT_LABEL, APP_CONSENT_RISKS } from "../repoAccess";
import { Banner, LoadingBlock } from "../ui/kit";

/** Что подпись согласия не покрывает, видно всегда: статьи выходят без просмотра; сборка на любой ветке выкладывает до слияния. */
const SHOWN_RISKS = APP_CONSENT_RISKS.filter((r) => r.startsWith("Статьи выходят сами") || r.includes("в любую ветку"));

/**
 * Подключение репозитория сайта через приложение Echo AI на GitHub (docs/GITHUB-APP.md, раздел 3): рекомендуемый способ, токен
 * создавать не нужно. Риски и согласие показываем до ухода на GitHub; кнопка «Установить» ведет на установку, «Приложение уже
 * установлено» только просит подтвердить доступ (второй сайт, повторное подключение).
 */
export function GithubAppConnect({ stale, busy, onStart }: { stale: boolean; busy: boolean; onStart: (mode: "install" | "authorize") => void }) {
  const [consent, setConsent] = useState(false);
  return (
    <div className="stack" data-github-app>
      <h3 style={{ fontSize: 16, margin: 0 }}>Подключить через GitHub (рекомендуем)</h3>
      <p className="small muted" style={{ margin: 0 }}>
        Пароли и ключи не нужны. На GitHub выберите аккаунт или организацию, где лежит сайт, затем «Only select repositories» и один репозиторий сайта, нажмите «Install» и «Authorize»: вы вернетесь сюда сами. Если приложение уже стоит, GitHub откроет его настройки и сам сюда не вернет: отметьте репозиторий сайта, нажмите «Save», вернитесь сюда и нажмите «Приложение уже установлено». В организацию приложение ставит ее владелец.
      </p>
      {stale ? (
        <Banner kind="warn">
          Текст согласия обновился, а эта страница открыта со старым. Обновите страницу и прочитайте новый текст.{" "}
          <button className="btn sm" type="button" onClick={() => window.location.reload()}>
            Обновить страницу
          </button>
        </Banner>
      ) : (
        <>
          {/* решение 849: риски свернуты, суть согласия в подписи галочки; выход статей без просмотра (решение 1478) и до слияния
              подпись не покрывает, поэтому эти пункты видны над галочкой всегда */}
          <details className="stack" data-app-consent-risks>
            <summary className="small">Что получит приложение и что важно знать</summary>
            <ul className="stack small" style={{ margin: "8px 0 0", paddingLeft: 18 }}>
              {APP_CONSENT_RISKS.filter((r) => !SHOWN_RISKS.includes(r)).map((r) => (
                <li key={r}>{r}</li>
              ))}
            </ul>
          </details>
          {SHOWN_RISKS.map((r) => (
            <p key={r} className="small" style={{ margin: 0 }} data-app-shown-risk>
              {r}
            </p>
          ))}
          <label className="row small" style={{ alignItems: "flex-start", gap: 8 }}>
            <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
            <span>{APP_CONSENT_LABEL}</span>
          </label>
          <div className="row">
            <button className="btn primary" type="button" disabled={busy || !consent} onClick={() => onStart("install")}>
              Установить приложение Echo AI в GitHub
            </button>
            <button className="btn ghost" type="button" disabled={busy || !consent} onClick={() => onStart("authorize")}>
              Приложение уже установлено
            </button>
          </div>
        </>
      )}
    </div>
  );
}

/** Выбор репозитория, когда приложение видит несколько (?connected=github&choose=1): список живет у нас 10 минут. */
export function RepoChooser({ onChosen, onChanged, onClose }: { onChosen: (data: Access) => void; onChanged: () => void; onClose: () => void }) {
  const api = useApi();
  const [items, setItems] = useState<GithubAppChoice[] | null>(null);
  const [notes, setNotes] = useState({ more: false, wholeAccount: false, hidden: false });
  const [picked, setPicked] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    api.getGithubAppChoices().then(
      (got) => {
        if (!alive.current) return;
        setItems(got.items);
        setNotes({ more: got.more, wholeAccount: got.wholeAccount, hidden: got.hidden });
      },
      (e) => {
        if (!alive.current) return;
        setItems([]);
        setError(githubAppErrorText(e));
      },
    );
    return () => {
      alive.current = false;
    };
  }, [api]);

  async function choose() {
    const c = items?.find((x) => `${x.installation_id}:${x.repository_id}` === picked);
    if (!c) return;
    setBusy(true);
    setError(null);
    try {
      const saved = await api.chooseGithubAppRepo(c.installation_id, c.repository_id);
      if (alive.current) onChosen(saved);
    } catch (err) {
      if (!alive.current) return;
      setError(githubAppErrorText(err));
      if (err instanceof ApiRequestError && (err.code === "superseded" || err.code === "site_changed")) {
        setItems([]); // список относился к прежнему подключению: выбирать из него больше нечего
        onChanged();
      }
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  return (
    <div className="stack" data-repo-chooser>
      <b>Выберите репозиторий сайта</b>
      {items === null && <LoadingBlock rows={1} label="Загружаем список репозиториев" />}
      {items !== null && items.length > 0 && (
        <fieldset className="stack" style={{ border: 0, padding: 0, margin: 0 }}>
          <legend className="small muted">Отметьте репозиторий, из которого собирается сайт.</legend>
          {notes.wholeAccount && (
            <p className="small" data-whole-account style={{ margin: 0 }}>
              Вы дали приложению доступ ко всем репозиториям аккаунта («All repositories»). Нам нужен только репозиторий сайта: на странице приложения на GitHub, «Configure», можно выбрать «Only select repositories» и оставить только его.
            </p>
          )}
          {notes.more && (
            <p className="small muted" data-more style={{ margin: 0 }}>
              Показаны не все репозитории: сначала похожие на адрес сайта. Если нужного нет, оставьте приложению на GitHub («Configure», «Only select repositories») только репозиторий сайта и нажмите «Приложение уже установлено».
            </p>
          )}
          {notes.hidden && !notes.more && (
            <p className="small" data-hidden style={{ margin: 0 }}>
              Показаны не все: репозитории аккаунта, где лежит программа Echo AI, подключить нельзя. Если сайта в списке нет, ничего не выбирайте: перенесите репозиторий сайта в другой аккаунт или организацию на GitHub.
            </p>
          )}
          {items.map((c) => {
            const key = `${c.installation_id}:${c.repository_id}`;
            return (
              <label key={key} className="row small" style={{ alignItems: "flex-start", gap: 8 }}>
                <input type="radio" name="github-repo" value={key} checked={picked === key} onChange={() => setPicked(key)} />
                <span>
                  {c.repo} <span className="muted">(аккаунт {c.account}{c.names_site ? ", указан адрес этого сайта" : ""})</span>
                </span>
              </label>
            );
          })}
        </fieldset>
      )}
      {error && <Banner kind="crit">{error}</Banner>}
      <div className="row">
        {items !== null && items.length > 0 && (
          <button className="btn primary" type="button" disabled={busy || !picked} onClick={() => void choose()}>
            {busy ? "Подключаем…" : "Подключить выбранный"}
          </button>
        )}
        <button className="btn ghost" type="button" disabled={busy} onClick={onClose}>
          {items !== null && items.length === 0 ? "Закрыть" : "Не выбирать сейчас"}
        </button>
      </div>
    </div>
  );
}
