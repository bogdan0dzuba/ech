import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type RepoAccess as Access } from "../api/types";
import { useMe } from "../auth/session";
import { repoErrorText, repoReasonText } from "../errors";
import { CONSENT_LABEL, CONSENT_RISKS, CONSENT_VERSION, DISCONNECT_NOTE, expiryNote, GITHUB_TOKEN_URL, REMOTE_MANUAL, REMOTE_OK } from "../repoAccess";
import { isOwner } from "../roles";
import { repoAiTask } from "../setupTasks";
import { Badge, Banner, fmtDate, LoadingBlock } from "../ui/kit";
import { CopyForAi } from "./CopyForAi";
import { StepHead } from "./SetupSteps";

type Load = { status: "loading" } | { status: "failed"; message: string } | { status: "ready"; data: Access };

/**
 * Блок «Доступ к репозиторию сайта» (канал «репозиторий сайта», решение 131, docs/SITE-REPO.md, раздел 9): для сайта,
 * собранного из git (Astro, Hugo, Next.js и др.). Статьи выходят запросом на слияние (PR) в репозиторий клиента, сливает его
 * сам клиент. До подключения: шаги «как на GitHub» и «Скопировать для ИИ» (задание только объясняет, токен ИИ не получает),
 * риски и согласие, поля репозитория и токена. Токен создает и вставляет только владелец; в ответах сервера он не возвращается,
 * после отправки поле очищается всегда (и при успехе, и при ошибке), в состоянии экрана токен живет только до отправки.
 * Владелец подключает, проверяет, заменяет и отключает; остальные участники видят только статус.
 * hideWhenNone: показывать, только если доступ есть (сайт уже не отмечен как собранный из репозитория, а токен остался:
 * его нужно уметь отключить).
 */
export function RepoAccess({ hideWhenNone = false }: { hideWhenNone?: boolean }) {
  const api = useApi();
  const me = useMe();
  const siteUrl = me.site?.url ?? null;
  const owner = isOwner(me);
  const [load, setLoad] = useState<Load>({ status: "loading" });
  const [repo, setRepo] = useState("");
  const [token, setToken] = useState("");
  const [consent, setConsent] = useState(false);
  const [formOpen, setFormOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [outdated, setOutdated] = useState(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const fetchState = useCallback(() => {
    api.getRepoAccess().then(
      (data) => alive.current && setLoad({ status: "ready", data }),
      (e) => alive.current && setLoad({ status: "failed", message: repoErrorText(e) }),
    );
  }, [api]);
  useEffect(() => {
    fetchState();
  }, [fetchState]);

  const data = load.status === "ready" ? load.data : null;
  const has = data !== null && data.status !== "none";
  // Страница открыта со старым текстом согласия (сервер ждет другую версию): сохранять с ним нельзя, нужна свежая страница
  const stale = outdated || (data !== null && data.consent_version !== CONSENT_VERSION);
  if (hideWhenNone && data !== null && !has) return null;
  if (hideWhenNone && data === null) return null; // загрузка и сбой чтения: у кого репозитория не было, плашку не показываем

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!data || stale) return;
    const input = { repo: repo.trim(), token: token.trim(), consent, consent_version: CONSENT_VERSION };
    setToken(""); // стираем сразу: и при успехе, и при ошибке
    setBusy(true);
    setError(null);
    setNote(null);
    setProblem(null);
    try {
      const saved = await api.saveRepoAccess(input);
      if (!alive.current) return;
      setLoad({ status: "ready", data: saved });
      setFormOpen(false);
      setRepo("");
      setConsent(false);
    } catch (err) {
      if (!alive.current) return;
      setError(repoErrorText(err));
      if (err instanceof ApiRequestError && err.code === "consent_outdated") {
        setConsent(false); // согласие относилось к старому тексту: повторять с этой страницы нельзя, только обновить ее
        setOutdated(true);
      }
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function check() {
    setBusy(true);
    setError(null);
    setNote(null);
    setProblem(null);
    try {
      const r = await api.checkRepoAccess();
      if (!alive.current) return;
      const { problem: p, ...rest } = r;
      setLoad({ status: "ready", data: rest });
      if (p) setProblem(repoReasonText(p));
      else setNote(rest.status === "needs_action" && rest.reason === "forbidden" ? "Проверили: репозиторий читается, но запись не подтверждена. Сохраните токен с правом записи." : "Проверили: доступ читается.");
    } catch (err) {
      if (alive.current) setError(repoErrorText(err));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function disconnect() {
    setBusy(true);
    setError(null);
    try {
      const r = await api.disconnectRepoAccess();
      if (!alive.current) return;
      setNote(r.remote_revoked ? REMOTE_OK : REMOTE_MANUAL);
      setConfirm(false);
      setFormOpen(false);
      fetchState();
    } catch (err) {
      if (alive.current) setError(repoErrorText(err));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  const expiry = data && has ? expiryNote(data.expires_at) : null;
  const showForm = owner && data !== null && (formOpen || !has) && !confirm && !stale;
  const showStale = owner && data !== null && (formOpen || !has) && !confirm && stale;

  return (
    <section className="card stack" aria-labelledby="repo-h">
      <div className="panel-title">
        <h2 id="repo-h" style={{ fontSize: 18 }}>
          Доступ к репозиторию сайта
        </h2>
        {data?.status === "active" && <Badge tone="ok">Подключено</Badge>}
        {data?.status === "no_format" && <Badge tone="accent">Ждет настройки формата</Badge>}
        {data?.status === "needs_action" && <Badge tone="warn">Нужно действие</Badge>}
        {data?.status === "none" && <Badge>Не подключено</Badge>}
      </div>

      {load.status === "loading" && <LoadingBlock rows={1} label="Проверяем состояние доступа" />}
      {load.status === "failed" && (
        <Banner kind="crit">
          {load.message}{" "}
          <button className="btn sm" onClick={() => { setLoad({ status: "loading" }); fetchState(); }}>
            Повторить
          </button>
        </Banner>
      )}

      {data && (
        <>
          {has && hideWhenNone && (me.site?.blog_place === "subdomain" || me.site?.blog_place === "none") && (
            <Banner kind="warn">
              Вы ответили, что статьи выходят на поддомене, а доступ к репозиторию сайта еще подключен. Пока он подключен, статьи ждут, чтобы одна статья не вышла на двух адресах. Отключите доступ ниже или поменяйте ответ на «В разделе моего сайта».
            </Banner>
          )}
          {has && (
            <dl className="stack small" style={{ margin: 0 }}>
              <div><dt className="muted">Репозиторий</dt><dd style={{ margin: 0 }}>{data.repo ?? "нет данных"}</dd></div>
              <div><dt className="muted">Токен</dt><dd style={{ margin: 0 }}>{data.token_mask ?? "нет данных"}</dd></div>
              <div><dt className="muted">Последняя проверка</dt><dd style={{ margin: 0 }}>{fmtDate(data.checked_at)}</dd></div>
              {data.format && (
                <div>
                  <dt className="muted">Формат статьи</dt>
                  <dd style={{ margin: 0 }}>папка {data.format.dir ?? "нет данных"}, адрес {data.format.url ?? "нет данных"}</dd>
                </div>
              )}
            </dl>
          )}

          {expiry && expiry.tone === "info" && <p className="small muted" data-expiry="info">{expiry.text}</p>}
          {expiry && expiry.tone !== "info" && <Banner kind={expiry.tone === "crit" ? "crit" : "warn"}>{expiry.text}</Banner>}

          {data.status === "no_format" && (
            <Banner kind="info">
              Доступ сохранен. Папку статей и адрес страниц настраивает команда Echo AI по образцу из вашего репозитория. Пока формат не подтвержден, статьи не выходят.
            </Banner>
          )}
          {data.status === "active" && (
            <p className="small muted">Статьи приходят в ваш репозиторий запросом на слияние. Слейте его, и после выкладки сайта мы проверим страницу и отметим статью вышедшей.</p>
          )}
          {data.status === "needs_action" && (
            <Banner kind="warn">{repoReasonText(data.reason) ?? "Доступ перестал работать. Проверьте его или сохраните токен заново."}</Banner>
          )}
          {data.status === "none" && repoReasonText(data.reason) && <Banner kind="info">{repoReasonText(data.reason)}</Banner>}
          {note && <Banner kind="info">{note}</Banner>}
          {problem && <Banner kind="warn">{problem} Статус доступа не менялся.</Banner>}
          {error && <Banner kind="crit">{error}</Banner>}

          {!owner && <p className="small muted">Доступ к репозиторию меняет только владелец проекта.</p>}

          {showStale && (
            <Banner kind="warn">
              Текст согласия обновился, а эта страница открыта со старым. Обновите страницу, прочитайте новый текст и сохраните токен заново.{" "}
              <button className="btn sm" type="button" onClick={() => window.location.reload()}>
                Обновить страницу
              </button>
            </Banner>
          )}

          {owner && has && !confirm && (
            <div className="row">
              <button className="btn" onClick={() => void check()} disabled={busy}>
                {busy ? "Проверяем…" : "Проверить доступ"}
              </button>
              {!formOpen && (
                <button className="btn ghost" onClick={() => { setFormOpen(true); setError(null); setNote(null); setProblem(null); }} disabled={busy}>
                  Заменить токен
                </button>
              )}
              <button className="btn danger" onClick={() => setConfirm(true)} disabled={busy}>
                Отключить
              </button>
            </div>
          )}
          {owner && confirm && (
            <Banner kind="warn">
              <b>Отключить доступ к репозиторию?</b> {DISCONNECT_NOTE}
              <span className="row" style={{ marginTop: 10 }}>
                <button className="btn danger sm" onClick={() => void disconnect()} disabled={busy}>
                  {busy ? "Отключаем…" : "Да, отключить"}
                </button>
                <button className="btn ghost sm" onClick={() => setConfirm(false)} disabled={busy}>
                  Не отключать
                </button>
              </span>
            </Banner>
          )}

          {showForm && (
            <div className="stack">
              {!has && siteUrl && (
                <CopyForAi text={repoAiTask({ repo: repo.trim() || null, siteUrl, blogUrl: me.site?.blog_place === "path" ? me.site.blog_url : null })}>
                  Объяснит по шагам, как создать токен на GitHub. Самого токена в задании нет, и ИИ его не получает: вы вставляете его только сюда.
                </CopyForAi>
              )}
              <ol className="steps">
                <li className="step" data-step="repo-token">
                  <StepHead n={1}>Создайте токен на GitHub</StepHead>
                  <p className="small" style={{ margin: 0 }}>
                    Нужен fine-grained token (начинается с github_pat_). Название токена (Token name): Echo AI. «Only select repositories», один репозиторий сайта. Разрешения: Contents и Pull requests, оба Read and write; Metadata: Read-only ставится сам. Workflows, Administration, Secrets и другие не выдавайте. Срок: до года.
                  </p>
                  <p className="small" style={{ margin: 0 }}>
                    <a href={GITHUB_TOKEN_URL} target="_blank" rel="noopener noreferrer">Открыть страницу создания токена на GitHub</a>. Если репозиторий принадлежит организации, токен может ждать одобрения ее администратора.
                  </p>
                </li>
                <li className="step" data-step="repo-save">
                  <StepHead n={2}>Вставьте репозиторий и токен</StepHead>
                  <form className="stack" onSubmit={(e) => void submit(e)} autoComplete="off" aria-label="Токен репозитория сайта">
                    <div className="field">
                      <label htmlFor="repo-name">Репозиторий сайта</label>
                      <input id="repo-name" className="input" value={repo} onChange={(e) => setRepo(e.target.value)} maxLength={300} autoComplete="off" spellCheck={false} placeholder="владелец/название или ссылка github.com" />
                    </div>
                    <div className="field">
                      <label htmlFor="repo-token">Токен</label>
                      <input id="repo-token" className="input" type="password" value={token} onChange={(e) => setToken(e.target.value)} maxLength={300} autoComplete="off" spellCheck={false} />
                      <p className="hint">Токен вставляйте только сюда: не отправляйте его в почту, мессенджеры и ИИ-чат, в том числе нам. После отправки поле очищается.</p>
                    </div>
                    <div className="stack" data-consent-risks>
                      <b className="small">Что важно знать до согласия</b>
                      <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
                        {CONSENT_RISKS.map((r) => (
                          <li key={r}>{r}</li>
                        ))}
                      </ul>
                    </div>
                    <label className="row small" style={{ alignItems: "flex-start", gap: 8 }}>
                      <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
                      <span>{CONSENT_LABEL}</span>
                    </label>
                    <div className="row">
                      <button className="btn primary" type="submit" disabled={busy || !repo.trim() || !token.trim() || !consent}>
                        {busy ? "Проверяем…" : "Проверить и сохранить"}
                      </button>
                      {has && (
                        <button className="btn ghost" type="button" disabled={busy} onClick={() => { setFormOpen(false); setToken(""); setConsent(false); }}>
                          Отмена
                        </button>
                      )}
                    </div>
                  </form>
                </li>
              </ol>
            </div>
          )}
        </>
      )}
    </section>
  );
}
