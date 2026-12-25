import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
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
import { ClientMarks } from "./ClientMarks";

/**
 * Действия над клиентом в карточке (раньше стояли в строке таблицы): вход в кабинет на просмотр, пауза публикаций,
 * исходный срез, облачный бриф, стратегия, формат статьи, slug. Каждое действие проверяет сервер на своем
 * маршруте. Тариф стоит вверху карточки (ClientPlan) (раздел «Клиенты», режим поддержки закрыт для /api/admin).
 */
export default function ClientActions({ row, name, canRename, canManageService, onChanged }: { row: AdminClient; name: string; canRename: boolean; canManageService: boolean; onChanged: () => void }) {
  const api = useApi();
  const c = row;
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState("");
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reauth, setReauth] = useState(false);
  const [pauseAsk, setPauseAsk] = useState(false);
  const [pauseReason, setPauseReason] = useState("");
  const [pauseBusy, setPauseBusy] = useState(false);
  // «Проверить» в строке списка ведет сразу к проверке сведений о компании
  const loc = useLocation(), navigate = useNavigate();
  const [asked] = useState(loc.hash === "#brief");
  const brief = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!asked) return;
    brief.current?.scrollIntoView?.({ block: "start" });
    // карточка перечитывается после каждого действия: второй раз к проверке не уводим
    navigate(loc.pathname + loc.search, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const [panel, setPanel] = useState<"brief" | "strategy" | "baseline" | "repo" | "pages" | "activation" | null>(asked ? "brief" : null);
  const toggle = (what: NonNullable<typeof panel>) => setPanel((now) => (now === what ? null : what));
  const [baselineNow, setBaselineNow] = useState<AdminClient["baseline"] | null>(null);
  const baseline = baselineNow ?? c.baseline;
  const bl = baselineBadge(baseline);

  async function setPause(pause: boolean) {
    setPauseBusy(true);
    setError(null);
    try {
      if (pause) await api.pauseClientPublishing(c.id, pauseReason);
      else await api.resumeClientPublishing(c.id);
      setPauseAsk(false);
      setPauseReason("");
      onChanged();
    } catch (e) {
      setError(aiKeyErrorText(e));
    } finally {
      setPauseBusy(false);
    }
  }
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

      <div className="cl-action">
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
      </div>

      <div className="cl-action">
        <div>
          <b>Метка и архив</b>
          <ClientMarks c={c} name={name} onChanged={() => onChanged()} />
        </div>
      </div>

      <div className="cl-action">
        <div>
          <b>Публикации статей</b>
          {c.publishing_paused ? (
            <p className="small">
              <Badge tone="warn">На паузе{c.publishing_paused.by === "admin" ? " (админ)" : c.publishing_paused.by === "client" ? " (клиент)" : ""}</Badge>{" "}
              <span className="muted">{c.publishing_paused.reason || "причина не указана"}</span>
            </p>
          ) : (
            <p className="small muted">Пауза не установлена. Паузу ставит админ или клиент.</p>
          )}
        </div>
        {c.publishing_paused ? (
          <button className="btn sm" disabled={pauseBusy} onClick={() => void setPause(false)}>
            {pauseBusy ? "Снимаем…" : "Снять паузу"}
          </button>
        ) : pauseAsk ? (
          <span className="stack">
            <label className="xs" htmlFor={`pause-${c.id}`}>Причина паузы (обязательно)</label>
            <input className="input" id={`pause-${c.id}`} value={pauseReason} maxLength={500} onChange={(e) => setPauseReason(e.target.value)} />
            <span className="row">
              <button className="btn danger sm" disabled={pauseBusy || !pauseReason.trim()} onClick={() => void setPause(true)}>
                {pauseBusy ? "Ставим…" : "Поставить"}
              </button>
              <button className="btn ghost sm" disabled={pauseBusy} onClick={() => setPauseAsk(false)}>Отмена</button>
            </span>
          </span>
        ) : (
          <button className="btn sm" onClick={() => { setPauseAsk(true); setPauseReason(""); setError(null); }}>
            Поставить на паузу
          </button>
        )}
      </div>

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

      <div className="cl-action" id="brief" ref={brief}>
        <div>
          <b>Облачный бриф</b>
          <p className="small muted">Текст о клиенте для автора статей. Здесь его одобряют.</p>
        </div>
        <button className="btn sm" aria-expanded={panel === "brief"} onClick={() => toggle("brief")}>Открыть</button>
      </div>
      {panel === "brief" && <BriefPublicPanel key={c.id} clientId={c.id} name={c.name} onClose={() => setPanel(null)} />}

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
            <b>Формат статьи</b>
            <p className="small muted">Для сайта с публикацией через репозиторий.</p>
          </div>
          <button className="btn sm" aria-expanded={panel === "repo"} onClick={() => toggle("repo")}>Формат статьи</button>
        </div>
      )}
      {panel === "repo" && <RepoFormatPanel key={c.id} clientId={c.id} name={c.name} onClose={() => setPanel(null)} />}

      {c.site_url && (
        <div className="cl-action">
          <div>
            <b>Правка страниц</b>
            <p className="small muted">Заголовки, описания и ссылки на вышедших страницах. Согласуете вы, если клиент это разрешил.</p>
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

    </div>
  );
}
