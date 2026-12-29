import { useEffect, useRef, useState, type ReactNode } from "react";
import { useApi } from "../../api/context";
import type { AdminClient } from "../../api/types";
import { Badge, Banner } from "../../ui/kit";
import { aiKeyErrorText, isReauth } from "../aiKeysModel";
import BaselinePanel, { baselineBadge } from "../Baseline";
import BriefPublicPanel from "../BriefPublic";
import ClientPagesPanel from "../ClientPages";
import RepoFormatPanel from "../RepoFormat";
import ServiceActivationPanel from "../ServiceActivation";
import { SlugCell } from "../SlugCell";
import StrategyTopicsPanel from "../StrategyTopics";
import { TotpReauth } from "../Totp";

/** У какого клиента раскрыто «Техническое»: после действия карточка собирается заново, итог должен остаться на виду. */
let techOpen: string | null = null;
/** Переход по ссылке на форму, который уже открыл ее: карточка перечитана, а закрытая форма сама не открывается. */
let startUsed: string | null = null;

/**
 * «Техническое» карточки (children: состояние источников и аккаунта): исходный срез, автопубликация, сведения о компании, стратегия, формат статьи,
 * папка. Каждое действие проверяет сервер на своем маршруте. canSupport: кабинет сайта сотруднику не открыт (нет адреса), остается вход на просмотр с причиной.
 */
export default function ClientActions({ row, canRename, canSupport, canManageService, onChanged, start = null, children }: { row: AdminClient; /** переход по ссылке на «Формат статьи» (location.key): форма открыта сразу */ start?: string | null; canRename: boolean; canSupport: boolean; canManageService: boolean; onChanged: () => void; children: ReactNode }) {
  const api = useApi();
  const c = row;
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState("");
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reauth, setReauth] = useState(false);
  const [panel, setPanel] = useState<"brief" | "strategy" | "baseline" | "repo" | "pages" | "activation" | null>(() => { if (!start || start === startUsed) return null; techOpen = c.id; return "repo"; });
  const format = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!start || start === startUsed) return;
    startUsed = start;
    format.current?.scrollIntoView?.({ block: "start" });
  }, [start]);
  const toggle = (what: NonNullable<typeof panel>) => setPanel((now) => (now === what ? null : what));
  const [baselineNow, setBaselineNow] = useState<AdminClient["baseline"] | null>(null);
  const baseline = baselineNow ?? c.baseline;
  const bl = baselineBadge(baseline);

  async function openSupport() {
    setOpening(true);
    setError(null);
    try {
      await api.startSupport(c.id, reason);
      window.location.assign("/"); // кабинет клиента на просмотр: данные подтянутся заново
    } catch (e) {
      if (isReauth(e)) setReauth(true);
      else setError(aiKeyErrorText(e));
      setOpening(false);
    }
  }

  return (
    <div className="cl-actions">
      {error && <Banner kind="crit">{error}</Banner>}
      {reauth && <TotpReauth text="Для входа в режим поддержки подтвердите вход кодом из приложения." onDone={() => setReauth(false)} />}

      {canSupport && <div className="cl-action">
        <div>
          <b>Кабинет клиента</b>
          <p className="small muted">Откроется на 30 минут только для чтения, вход записывается в журнал.</p>
        </div>
        {asking ? (
          <span className="stack">
            <label className="xs" htmlFor={`why-${c.id}`}>Причина входа (обязательно)</label>
            <input className="input" id={`why-${c.id}`} value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
            <span className="row">
              <button className="btn primary sm" disabled={opening || !reason.trim()} onClick={() => void openSupport()}>
                {opening ? "Открываем…" : "Войти"}
              </button>
              <button className="btn ghost sm" disabled={opening} onClick={() => setAsking(false)}>Отмена</button>
            </span>
          </span>
        ) : (
          <button className="btn sm" disabled={opening} onClick={() => { setAsking(true); setReason(""); setError(null); }}>
            Войти как поддержка
          </button>
        )}
      </div>}

      <details className="cl-tech" open={techOpen === c.id} onToggle={(e) => { techOpen = e.currentTarget.open ? c.id : techOpen === c.id ? null : techOpen; }}>
        <summary>Техническое</summary>
      {children}
      {c.site_url && (
        <div className="cl-action">
          <div>
            <b>Формат статьи</b>
            <p className="small muted">Для сайта с публикацией через репозиторий.</p>
          </div>
          <button className="btn sm" aria-expanded={panel === "repo"} onClick={() => toggle("repo")}>Формат статьи</button>
        </div>
      )}
      <div ref={format}>{panel === "repo" && <RepoFormatPanel key={c.id} clientId={c.id} name={c.name} onClose={() => setPanel(null)} />}</div>

      <div className="cl-action">
        <div>
          <b>Исходный срез</b>
          <p className="small"><Badge tone={bl.tone} plain={!bl.tone}>{bl.label}</Badge></p>
        </div>
        {baseline.state !== "no_site" && baseline.state !== "unknown" ? (
          <button className="btn sm" aria-expanded={panel === "baseline"} onClick={() => toggle("baseline")}>Срез</button>
        ) : (
          <span />
        )}
      </div>
      {panel === "baseline" && <BaselinePanel key={c.id} clientId={c.id} name={c.name} onClose={() => setPanel(null)} onChanged={(b) => setBaselineNow(b)} />}

      {canManageService && (
        <div className="cl-action">
          <div>
            <b>Автопубликация по тарифу</b>
            <p className="small muted">Выбрать сайт и оплаченный пакет для ежедневных статей.</p>
          </div>
          <button className="btn sm" aria-expanded={panel === "activation"} onClick={() => toggle("activation")}>Настроить</button>
        </div>
      )}
      {panel === "activation" && <ServiceActivationPanel key={c.id} clientId={c.id} name={c.name} onClose={() => { setPanel(null); onChanged(); }} />}

      <div className="cl-action">
        <div><b>Сведения о компании</b></div>
        <button className="btn sm" aria-expanded={panel === "brief"} onClick={() => toggle("brief")}>Открыть</button>
      </div>
      {panel === "brief" && <BriefPublicPanel key={c.id} clientId={c.id} onClose={() => setPanel(null)} />}

      <div className="cl-action">
        <div>
          <b>Стратегия</b>
          <p className="small muted">Темы статей и потолок статей в месяц.</p>
        </div>
        <button className="btn sm" aria-expanded={panel === "strategy"} onClick={() => toggle("strategy")}>Стратегия</button>
      </div>
      {panel === "strategy" && <StrategyTopicsPanel key={c.id} clientId={c.id} name={c.name} onClose={() => setPanel(null)} onOpenBrief={() => setPanel("brief")} />}

      {c.site_url && (
        <div className="cl-action">
          <div>
            <b>Страницы сайта и Яндекс</b>
            <p className="small muted">Что пишет о сайте Яндекс; правка заголовков, описаний и ссылок, если клиент это разрешил.</p>
          </div>
          <button className="btn sm" aria-expanded={panel === "pages"} onClick={() => toggle("pages")}>Править страницы</button>
        </div>
      )}
      {panel === "pages" && <ClientPagesPanel key={c.id} clientId={c.id} name={c.name} onClose={() => setPanel(null)} />}

      <div className="cl-action">
        <div>
          <b>Папка статей (slug)</b>
          <p className="small muted">Имя клиента в файлах статей.</p>
        </div>
        <SlugCell client={c} canRename={canRename} onRenamed={onChanged} />
      </div>
      </details>
    </div>
  );
}
