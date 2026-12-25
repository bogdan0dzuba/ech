import { useCallback, useEffect, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type SiteBotState } from "../api/types";
import { CopyButton } from "../screens/ProviderGuide";
import { Badge, Banner, toast } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
import { aiKeyErrorText } from "./aiKeysModel";

const POLL_MS = 3000;

function errorText(e: unknown): string {
  if (e instanceof ApiRequestError && e.code === "not_configured") return "Бот Echo AI еще не настроен. Его токен вводит суперадмин: «Telegram-бот».";
  return aiKeyErrorText(e);
}

/** Диагностика через бота: сотрудник привязывает свой личный чат, дальше присылает адрес и получает PDF без входа сюда. */
export default function SiteBot() {
  const api = useApi();
  const alive = useAlive();
  const [state, setState] = useState<SiteBotState | null>(null);
  const [code, setCode] = useState<{ link: string; expires_at: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const next = await api.getSiteBot();
      if (!alive.current) return null;
      setState(next);
      setError(null);
      return next;
    } catch (e) {
      if (alive.current) setError(errorText(e));
      return null;
    }
  }, [api, alive]);
  useEffect(() => void load(), [load]);

  useEffect(() => {
    if (!code) return;
    const timer = window.setInterval(() => {
      void load().then((next) => {
        if (!alive.current) return;
        if (next?.linked && !next.code_pending) {
          setCode(null);
          setError(null);
          toast("Бот подключен");
        } else if (Date.now() > Date.parse(code.expires_at)) {
          setCode(null);
          setError("Время ссылки вышло. Получите новую.");
        }
      });
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [code, load, alive]);

  async function act(work: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (e) {
      if (alive.current) setError(errorText(e));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  return (
    <section className="card stack" aria-labelledby="sb-h">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="sb-h">Диагностика в Telegram</h2>
        {state && <Badge tone={state.linked ? "ok" : undefined}>{state.linked ? "Подключена" : "Не подключена"}</Badge>}
      </div>
      {state?.bot && (
        <a href={`https://t.me/${state.bot}`} target="_blank" rel="noreferrer noopener" style={{ fontSize: 20, fontWeight: 650, overflowWrap: "anywhere" }}>@{state.bot}</a>
      )}
      <p className="small muted" style={{ margin: 0 }}>
        {state?.linked
          ? "Пришлите боту адрес сайта: в ответ придет PDF, который можно сразу переслать клиенту."
          : "Пришлите боту адрес сайта, и он ответит файлом PDF. Сначала подключите его к своему Telegram."}
        {" "}Каждый админ подключает свой Telegram сам, один раз.
      </p>
      {state?.linked && state.bot && (
        <div className="stack small" style={{ gap: 6 }}>
          <span>В группе: добавьте туда этого бота обычным участником, скопируйте команду и допишите адрес сайта. Бот ответит только подключенным админам, но отчет увидят все участники.</span>
          <div className="row">
            <code style={{ overflowWrap: "anywhere" }}>{`/diagnostika@${state.bot} адрес сайта`}</code>
            <CopyButton value={`/diagnostika@${state.bot} `} what="команду для группы" />
          </div>
        </div>
      )}
      {error && <Banner kind="crit">{error}{!state && <> <button className="btn sm" type="button" onClick={() => void load()}>Повторить</button></>}</Banner>}
      {code ? (
        <Banner kind="info">
          <span className="row">
            <a className="btn sm" href={code.link} target="_blank" rel="noreferrer noopener">Открыть бота</a>
            <button className="btn ghost sm" type="button" onClick={() => setCode(null)}>Отмена</button>
          </span>
          <span className="small" style={{ display: "block", marginTop: 10 }}>В Telegram нажмите Start. Ссылка только для вас: не пересылайте ее.</span>
        </Banner>
      ) : state && (
        <div className="row">
          <button className="btn sm" type="button" disabled={busy} onClick={() => void act(async () => {
            const next = await api.issueSiteBotCode();
            if (alive.current) setCode(next);
          })}>{state.linked ? "Подключить другой чат" : "Подключить бота"}</button>
          {state.linked && (
            <button className="btn ghost sm" type="button" disabled={busy} onClick={() => void act(async () => {
              const next = await api.unlinkSiteBot();
              if (!alive.current) return;
              setState(next);
              toast("Бот отключен");
            })}>Отключить бота</button>
          )}
        </div>
      )}
    </section>
  );
}
