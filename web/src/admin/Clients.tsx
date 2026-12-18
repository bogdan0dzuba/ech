import { useState } from "react";
import { useApi } from "../api/context";
import type { AdminClient } from "../api/types";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import BaselinePanel, { baselineBadge } from "./Baseline";
import BriefPublicPanel from "./BriefPublic";
import ClientInvites from "./ClientInvites";
import RepoFormatPanel from "./RepoFormat";
import ServicePackagePanel from "./ServicePackage";
import StrategyTopicsPanel from "./StrategyTopics";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { DeletionRequests } from "./DeletionRequests";
import { SlugCell } from "./SlugCell";
import { aiKeyErrorText, isAdminOnly, isReauth, isSectionClosed } from "./aiKeys";
import { TotpReauth } from "./Totp";

const YANDEX: Record<NonNullable<AdminClient["yandex"]>, { label: string; tone?: "ok" | "warn" }> = {
  connected: { label: "Подключен", tone: "ok" },
  action_required: { label: "Нужно действие", tone: "warn" },
  revoked: { label: "Отозван" },
};

/** Список клиентов (Issue #192) и вход в кабинет клиента на просмотр (Issue #90). Статусы и оплаты в разделе «ДДС и финансы» (Issue #93). */
export default function Clients() {
  const api = useApi();
  const [page, setPage] = useState(0);
  const [opening, setOpening] = useState<string | null>(null);
  const [asking, setAsking] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [openError, setOpenError] = useState<string | null>(null);
  const [reauth, setReauth] = useState(false);
  const [pauseAsk, setPauseAsk] = useState<string | null>(null);
  const [pauseReason, setPauseReason] = useState("");
  const [pauseBusy, setPauseBusy] = useState<string | null>(null);
  const [briefFor, setBriefFor] = useState<{ id: string; name: string } | null>(null);
  const [packageFor, setPackageFor] = useState<{ id: string; name: string } | null>(null);
  const [strategyFor, setStrategyFor] = useState<{ id: string; name: string } | null>(null);
  const [baselineFor, setBaselineFor] = useState<{ id: string; name: string } | null>(null);
  const [repoFor, setRepoFor] = useState<{ id: string; name: string } | null>(null);
  // состояние среза после действий на панели: строку обновляем на месте, иначе перезагрузка списка закрыла бы панель
  const [baselineNow, setBaselineNow] = useState<Record<string, AdminClient["baseline"]>>({});
  async function setPause(id: string, pause: boolean) {
    setPauseBusy(id);
    setOpenError(null);
    try {
      if (pause) await api.pauseClientPublishing(id, pauseReason);
      else await api.resumeClientPublishing(id);
      setPauseAsk(null);
      setPauseReason("");
      q.retry();
    } catch (e) {
      setOpenError(aiKeyErrorText(e));
    } finally {
      setPauseBusy(null);
    }
  }
  async function openSupport(id: string) {
    setOpening(id);
    setOpenError(null);
    try {
      await api.startSupport(id, reason);
      window.location.assign("/"); // кабинет клиента на просмотр: данные подтянутся заново
    } catch (e) {
      if (isReauth(e)) setReauth(true);
      else setOpenError(aiKeyErrorText(e));
      setOpening(null);
    }
  }
  const q = useAsync(() => api.listClients(page * 100), [api, page]);
  const head = <PageHead title="Клиенты" sub="Кто подключен к Echo AI. Только просмотр. «Войти как поддержка» открывает кабинет клиента на 30 минут только для чтения, вход записывается в журнал." />;

  if (q.status === "loading") return <div className="stack-lg">{head}<LoadingBlock rows={4} label="Загружаем клиентов" /></div>;
  if (q.status === "error") {
    if (isAdminOnly(q.error)) return <AdminOnlyNotice />;
    if (isSectionClosed(q.error)) return <SectionClosedNotice />;
    return <div className="stack-lg">{head}<ErrorState title="Не удалось загрузить клиентов" hint={aiKeyErrorText(q.error)} onRetry={q.retry} /></div>;
  }
  const { total, with_site, yandex_connected, can_rename_slug, items } = q.data;
  const baselineOf = (c: AdminClient) => baselineNow[c.id] ?? c.baseline;
  const waitingBaseline = items.filter((c) => baselineOf(c).waiting > 0).length;
  return (
    <div className="stack-lg">
      {head}
      <ClientInvites />
      <Banner kind="admin">
        Всего клиентов: {total}. С сайтом: {with_site}. Яндекс подключен: {yandex_connected}. Статусы аккаунтов и оплаты: «Финансы» → «Оплаты клиентов» (нужен раздел «ДДС и финансы»).
      </Banner>
      {waitingBaseline > 0 && (
        <Banner kind="warn">
          Ждут исходного среза (на этой странице): {waitingBaseline}. Пока срез не запечатан, их первая статья на сайт не выходит. Кнопка «Срез» в строке клиента; у клиента без сайта сначала нужен адрес сайта в его кабинете.
        </Banner>
      )}
      {openError && <Banner kind="crit">{openError}</Banner>}
      {reauth && <TotpReauth text="Для входа в режим поддержки подтвердите вход кодом из приложения." onDone={() => setReauth(false)} />}
      <DeletionRequests />
      {items.length === 0 ? (
        <EmptyState title="Нет данных">{page > 0 ? "На этой странице клиентов нет." : "Клиентов пока нет."}</EmptyState>
      ) : (
        <div className="table-wrap cards">
          <table className="t t-cards">
            <thead>
              <tr>
                <th>Клиент</th>
                <th>Slug (папка статей)</th>
                <th>Сайт</th>
                <th>Создан</th>
                <th>Последний вход</th>
                <th>Яндекс</th>
                <th>Исходный срез</th>
                <th>Публикации</th>
                <th>Кабинет</th>
                <th>Облачный бриф</th>
                <th>Стратегия</th>
                <th>Тариф</th>
              </tr>
            </thead>
            <tbody>
              {items.map((c) => {
                const ya = c.yandex ? YANDEX[c.yandex] : null;
                const bl = baselineBadge(baselineOf(c));
                return (
                  <tr key={c.id}>
                    <td className="card-title" data-label="Клиент">{c.name}</td>
                    <td data-label="Slug (папка статей)"><SlugCell client={c} canRename={can_rename_slug} onRenamed={q.retry} /></td>
                    <td data-label="Сайт">
                      <span className="stack">
                        {c.site_url ? c.site_url.replace(/^https?:\/\//, "") : "не указан"}
                        {c.site_url && (
                          <button className="btn ghost sm" onClick={() => setRepoFor({ id: c.id, name: c.name })}>
                            Формат статьи
                          </button>
                        )}
                      </span>
                    </td>
                    <td className="nowrap" data-label="Создан">{fmtDate(c.created_at)}</td>
                    <td className="nowrap" data-label="Последний вход">{c.last_login_at ? fmtDate(c.last_login_at) : "не входил"}</td>
                    <td data-label="Яндекс">{ya ? <Badge tone={ya.tone}>{ya.label}</Badge> : <Badge plain>Нет подключения</Badge>}</td>
                    <td data-label="Исходный срез">
                      <span className="stack">
                        <Badge tone={bl.tone} plain={!bl.tone}>{bl.label}</Badge>
                        {baselineOf(c).state !== "no_site" && baselineOf(c).state !== "unknown" && (
                          <button className="btn sm" onClick={() => setBaselineFor({ id: c.id, name: c.name })}>
                            Срез
                          </button>
                        )}
                      </span>
                    </td>
                    <td data-label="Публикации">
                      {c.publishing_paused ? (
                        <span className="stack">
                          <Badge tone="warn">На паузе{c.publishing_paused.by === "admin" ? " (админ)" : c.publishing_paused.by === "client" ? " (клиент)" : ""}</Badge>
                          <span className="xs muted">{c.publishing_paused.reason || "причина не указана"}</span>
                          <button className="btn sm" disabled={pauseBusy !== null} onClick={() => void setPause(c.id, false)}>
                            {pauseBusy === c.id ? "Снимаем…" : "Снять паузу"}
                          </button>
                        </span>
                      ) : pauseAsk === c.id ? (
                        <span className="stack">
                          <label className="xs" htmlFor={`pause-${c.id}`}>Причина паузы (обязательно)</label>
                          <input id={`pause-${c.id}`} value={pauseReason} maxLength={500} onChange={(e) => setPauseReason(e.target.value)} />
                          <span className="row">
                            <button className="btn danger sm" disabled={pauseBusy !== null || !pauseReason.trim()} onClick={() => void setPause(c.id, true)}>
                              {pauseBusy === c.id ? "Ставим…" : "Поставить"}
                            </button>
                            <button className="btn ghost sm" disabled={pauseBusy !== null} onClick={() => setPauseAsk(null)}>Отмена</button>
                          </span>
                        </span>
                      ) : (
                        <button className="btn sm" onClick={() => { setPauseAsk(c.id); setPauseReason(""); setOpenError(null); }}>
                          Поставить на паузу
                        </button>
                      )}
                    </td>
                    <td data-label="Кабинет">
                      {asking === c.id ? (
                        <span className="stack">
                          <label className="xs" htmlFor={`why-${c.id}`}>Причина входа (обязательно)</label>
                          <input id={`why-${c.id}`} value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
                          <span className="row">
                            <button className="btn primary sm" disabled={opening !== null || !reason.trim()} onClick={() => void openSupport(c.id)}>
                              {opening === c.id ? "Открываем…" : "Войти"}
                            </button>
                            <button className="btn ghost sm" disabled={opening !== null} onClick={() => setAsking(null)}>Отмена</button>
                          </span>
                        </span>
                      ) : (
                        <button className="btn sm" disabled={opening !== null} onClick={() => { setAsking(c.id); setReason(""); setOpenError(null); }}>
                          Войти как поддержка
                        </button>
                      )}
                    </td>
                    <td data-label="Облачный бриф">
                      <button className="btn sm" onClick={() => setBriefFor({ id: c.id, name: c.name })}>
                        Открыть
                      </button>
                    </td>
                    <td data-label="Стратегия">
                      <button className="btn sm" onClick={() => setStrategyFor({ id: c.id, name: c.name })}>
                        Стратегия
                      </button>
                    </td>
                    <td data-label="Тариф">
                      <button className="btn sm" onClick={() => setPackageFor({ id: c.id, name: c.name })}>
                        Тариф
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {briefFor && <BriefPublicPanel key={briefFor.id} clientId={briefFor.id} name={briefFor.name} onClose={() => setBriefFor(null)} />}
      {repoFor && <RepoFormatPanel key={repoFor.id} clientId={repoFor.id} name={repoFor.name} onClose={() => setRepoFor(null)} />}
      {packageFor && <ServicePackagePanel key={packageFor.id} clientId={packageFor.id} name={packageFor.name} onClose={() => setPackageFor(null)} />}
      {baselineFor && <BaselinePanel key={baselineFor.id} clientId={baselineFor.id} name={baselineFor.name} onClose={() => setBaselineFor(null)} onChanged={(b) => setBaselineNow((m) => ({ ...m, [baselineFor.id]: b }))} />}
      {strategyFor && (
        <StrategyTopicsPanel
          key={strategyFor.id}
          clientId={strategyFor.id}
          name={strategyFor.name}
          onClose={() => setStrategyFor(null)}
          onOpenBrief={() => setBriefFor({ id: strategyFor.id, name: strategyFor.name })}
        />
      )}
      <div className="row">
        <button className="btn" disabled={page === 0} onClick={() => setPage(page - 1)}>
          Назад
        </button>
        <button className="btn" disabled={(page + 1) * 100 >= total} onClick={() => setPage(page + 1)}>
          Дальше
        </button>
      </div>
    </div>
  );
}
