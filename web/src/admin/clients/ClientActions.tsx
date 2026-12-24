import { useState } from "react";
import { useApi } from "../../api/context";
import { emitProjectChanged } from "../../api/events";
import type { AdminClient } from "../../api/types";
import { Badge, Banner } from "../../ui/kit";
import { aiKeyErrorText, isReauth } from "../aiKeysModel";
import BaselinePanel, { baselineBadge } from "../Baseline";
import BriefPublicPanel from "../BriefPublic";
import ClientPagesPanel from "../ClientPages";
import RepoFormatPanel from "../RepoFormat";
import ServicePackagePanel from "../ServicePackage";
import ServiceActivationPanel from "../ServiceActivation";
import { SlugCell } from "../SlugCell";
import StrategyTopicsPanel from "../StrategyTopics";
import { TotpReauth } from "../Totp";

/**
 * Действия над клиентом в карточке (раньше стояли в строке таблицы): вход в кабинет на просмотр, пауза публикаций,
 * исходный срез, тариф, облачный бриф, стратегия, формат статьи, slug. Каждое действие проверяет сервер на своем
 * маршруте (раздел «Клиенты», режим поддержки закрыт для /api/admin).
 */
export default function ClientActions({ row, canRename, canManageFinance, canManageService, onChanged }: { row: AdminClient; canRename: boolean; canManageFinance: boolean; canManageService: boolean; onChanged: () => void }) {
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
  const [testBusy, setTestBusy] = useState(false);
  const [panel, setPanel] = useState<"brief" | "package" | "strategy" | "baseline" | "repo" | "pages" | "activation" | null>(null);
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
  async function setTest(test: boolean) {
    setTestBusy(true);
    setError(null);
    try {
      await api.setClientTest(c.id, test);
      emitProjectChanged(); // метки в переключателе сайтов берутся из данных входа
      onChanged();
    } catch (e) {
      setError(aiKeyErrorText(e));
    } finally {
      setTestBusy(false);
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
            <input id={`why-${c.id}`} value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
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
          <b>Тестовый проект</b>
          <p className="small muted">{c.test ? "Отмечен: стоит отдельно от клиентов, в «Что стоит» не попадает." : "Отметьте, если это не клиент: сайт встанет отдельно и не попадет в «Что стоит»."} Работу сайта метка не меняет.</p>
        </div>
        <button className="btn sm" disabled={testBusy} onClick={() => void setTest(!c.test)}>
          {testBusy ? "Сохраняем…" : c.test ? "Снять метку" : "Отметить тестовым"}
        </button>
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
            <input id={`pause-${c.id}`} value={pauseReason} maxLength={500} onChange={(e) => setPauseReason(e.target.value)} />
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
          <button className="btn sm" onClick={() => setPanel("baseline")}>Срез</button>
        ) : (
          <span />
        )}
      </div>

      {canManageFinance && <div className="cl-action">
        <div>
          <b>Тариф</b>
          <p className="small muted">{c.plan ? `Назначен: ${c.plan.title}` : "Не назначен"}</p>
        </div>
        <button className="btn sm" onClick={() => setPanel("package")}>Тариф</button>
      </div>}

      {canManageService && (
        <div className="cl-action">
          <div>
            <b>Автопубликация по тарифу</b>
            <p className="small muted">Выбрать сайт и оплаченный пакет для ежедневных статей.</p>
          </div>
          <button className="btn sm" onClick={() => setPanel("activation")}>Настроить</button>
        </div>
      )}

      <div className="cl-action">
        <div>
          <b>Облачный бриф</b>
          <p className="small muted">Текст о клиенте для автора статей. Здесь его одобряют.</p>
        </div>
        <button className="btn sm" onClick={() => setPanel("brief")}>Открыть</button>
      </div>

      <div className="cl-action">
        <div>
          <b>Стратегия</b>
          <p className="small muted">Темы статей и потолок статей в месяц.</p>
        </div>
        <button className="btn sm" onClick={() => setPanel("strategy")}>Стратегия</button>
      </div>

      {c.site_url && (
        <div className="cl-action">
          <div>
            <b>Формат статьи</b>
            <p className="small muted">Для сайта с публикацией через репозиторий.</p>
          </div>
          <button className="btn sm" onClick={() => setPanel("repo")}>Формат статьи</button>
        </div>
      )}

      {c.site_url && (
        <div className="cl-action">
          <div>
            <b>Правка страниц</b>
            <p className="small muted">Заголовки, описания и ссылки на вышедших страницах. Согласуете вы, если клиент это разрешил.</p>
          </div>
          <button className="btn sm" onClick={() => setPanel("pages")}>Править страницы</button>
        </div>
      )}

      <div className="cl-action">
        <div>
          <b>Папка статей (slug)</b>
          <p className="small muted">Имя клиента в файлах статей.</p>
        </div>
        <SlugCell client={c} canRename={canRename} onRenamed={onChanged} />
      </div>

      {panel === "activation" && <ServiceActivationPanel key={c.id} clientId={c.id} name={c.name} onClose={() => { setPanel(null); onChanged(); }} />}
      {panel === "brief" && <BriefPublicPanel key={c.id} clientId={c.id} name={c.name} onClose={() => setPanel(null)} />}
      {panel === "repo" && <RepoFormatPanel key={c.id} clientId={c.id} name={c.name} onClose={() => setPanel(null)} />}
      {panel === "pages" && <ClientPagesPanel key={c.id} clientId={c.id} name={c.name} onClose={() => setPanel(null)} />}
      {panel === "package" && <ServicePackagePanel key={c.id} clientId={c.id} name={c.name} onClose={() => { setPanel(null); onChanged(); }} />}
      {panel === "baseline" && <BaselinePanel key={c.id} clientId={c.id} name={c.name} onClose={() => setPanel(null)} onChanged={(b) => setBaselineNow(b)} />}
      {panel === "strategy" && <StrategyTopicsPanel key={c.id} clientId={c.id} name={c.name} onClose={() => setPanel(null)} onOpenBrief={() => setPanel("brief")} />}
    </div>
  );
}
