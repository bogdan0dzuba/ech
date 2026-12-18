// Черновик «О компании» на экране (решение 935, раздел 8.3, пакет П3): загрузка, первый запуск изучения, опрос раз в
// 3 секунды, пока сайт изучается, автосохранение с задержкой 800 мс и подтверждение. Правки клиента лежат операциями
// (pending, затем inflight) и накладываются на последний ответ сервера: так 409 у автосохранения клиенту не виден
// (перечитали черновик, наложили свои операции, отправили снова), а 409 у подтверждения не повторяется сам.
import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../../api/context";
import { ApiRequestError, type CompanyConfirmResult, type CompanyDraftOp, type CompanyProfileState } from "../../api/types";
import { briefErrorText } from "../../brief-fields";
import { applyOps, refreshWaitText } from "../../companyForm";
import { errorText } from "../../errors";

export const SAVE_DELAY_MS = 800;
export const POLL_MS = 3000;
/** Подряд перечитать черновик после 409 у автосохранения, прежде чем отложить повтор. */
const CONFLICT_TRIES = 3;

export type SaveStatus = "idle" | "saving" | "saved" | "retrying";
export type LoadState = { status: "loading" } | { status: "off" } | { status: "error"; error: unknown } | { status: "ready" };
export type ConfirmOutcome =
  | { kind: "ok"; result: CompanyConfirmResult }
  | { kind: "conflict" }
  | { kind: "field_changed"; field: string; brief_value: string; draft_value: string }
  | { kind: "error"; text: string };

const isRunning = (s: CompanyProfileState | null) => s !== null && (s.analysis.status === "running" || s.analysis.status === "queued");
const itemIds = (s: CompanyProfileState | null) => new Set((s?.fields ?? []).flatMap((f) => f.items.map((i) => i.id)));

/** Текст отказа записи черновика (PATCH и подтверждение) для клиента. */
export function draftErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "service_hold") return "Работа по проекту приостановлена, изменения сейчас не сохраняются. Подробности на Главной.";
    if (e.code === "editor_only") return "Менять сведения о компании может владелец или редактор проекта.";
    if (e.code === "support_read_only") return "В режиме поддержки сведения только для просмотра.";
    if (e.code === "not_implemented") return "Сохранение пока не работает: функцию включают. Изменения на экране не потеряются, пока страница открыта.";
    if (e.status === 422) return briefErrorText(e);
  }
  return errorText(e);
}

export function useCompanyDraft({ canWrite }: { canWrite: boolean }) {
  const api = useApi();
  const [load, setLoad] = useState<LoadState>({ status: "loading" });
  const [view, setView] = useState<CompanyProfileState | null>(null);
  const [saveStatus, setSaveStatus] = useState<SaveStatus>("idle");
  const [saveError, setSaveError] = useState<string | null>(null);
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [fresh, setFresh] = useState<ReadonlySet<string>>(new Set());
  const [startNote, setStartNote] = useState<string | null>(null);
  const r = useRef({
    server: null as CompanyProfileState | null,
    version: 0,
    seenVersion: 0,
    pending: [] as CompanyDraftOp[],
    inflight: [] as CompanyDraftOp[],
    flight: null as Promise<void> | null,
    timer: null as ReturnType<typeof setTimeout> | null,
    poll: null as ReturnType<typeof setTimeout> | null,
    started: false,
    alive: true,
    conflicts: 0,
    fails: 0,
  });

  /** Новый ответ сервера на экран: свои несохраненные операции поверх, новые элементы подсвечены. */
  const show = useCallback((s: CompanyProfileState, highlight: Iterable<string> | "diff" | null) => {
    const st = r.current;
    const before = itemIds(st.server);
    st.server = s;
    st.version = s.version;
    st.seenVersion = s.version;
    setView(applyOps(s, [...st.inflight, ...st.pending]));
    setSavedAt(s.saved_at);
    if (highlight === "diff") {
      if (before.size > 0) {
        const added = [...itemIds(s)].filter((id) => !before.has(id));
        if (added.length) setFresh(new Set(added));
      }
    } else if (highlight) setFresh(new Set(highlight));
  }, []);

  const fetchState = useCallback(() => Promise.resolve().then(() => api.getCompanyProfile()), [api]);

  const reload = useCallback(
    async (highlight: Iterable<string> | "diff" | null = "diff") => {
      const s = await fetchState();
      if (r.current.alive) show(s, highlight);
      return s;
    },
    [fetchState, show],
  );

  const schedulePoll = useCallback(() => {
    const st = r.current;
    if (st.poll) clearTimeout(st.poll);
    st.poll = setTimeout(async () => {
      st.poll = null;
      if (!st.alive) return;
      try {
        const s = await fetchState();
        if (!st.alive) return;
        // Пока правка в пути, ответ опроса может не знать ее версии: подождем следующего опроса.
        if (st.inflight.length === 0) show(s, "diff");
        if (isRunning(s) || st.inflight.length > 0) schedulePoll();
      } catch {
        if (st.alive) schedulePoll();
      }
    }, POLL_MS);
  }, [fetchState, show]);

  const flush = useCallback((): Promise<void> => {
    const st = r.current;
    if (st.timer) {
      clearTimeout(st.timer);
      st.timer = null;
    }
    if (st.flight) return st.flight;
    if (st.pending.length === 0) return Promise.resolve();
    st.inflight = st.pending;
    st.pending = [];
    setSaveStatus("saving");
    const run = (async () => {
      for (;;) {
        try {
          const res = await api.patchCompanyDraft(st.version, st.inflight);
          st.version = res.version;
          st.seenVersion = res.version;
          st.inflight = [];
          st.conflicts = 0;
          st.fails = 0;
          if (st.server) st.server = { ...st.server, version: res.version };
          if (st.alive) {
            setSavedAt(res.saved_at || new Date().toISOString());
            setSaveError(null);
            setSaveStatus(st.pending.length ? "saving" : "saved");
          }
          return;
        } catch (e) {
          if (e instanceof ApiRequestError && e.status === 409 && e.code === "version_conflict") {
            // Черновик поменялся (фоновое наложение фактов или другая вкладка): перечитать и наложить свои операции заново.
            // Много раз подряд: пауза перед следующим кругом, клиент видит «Не сохранилось, повторяем».
            st.conflicts += 1;
            if (st.conflicts > CONFLICT_TRIES) {
              setSaveStatus("retrying");
              await new Promise((res) => setTimeout(res, Math.min(30_000, 2000 * 2 ** Math.min(st.conflicts - CONFLICT_TRIES, 4))));
              if (!st.alive) return;
            }
            try {
              await reload("diff");
            } catch {
              /* перечитать не вышло: повтор ниже по сбою */
            }
            continue;
          }
          // 501 not_implemented (сервер до пакета П2) не повторяем: правки остаются только на экране.
          const retriable = !(e instanceof ApiRequestError) || e.status === 0 || (e.status >= 500 && e.status !== 501) || e.status === 429;
          if (retriable && st.alive) {
            st.fails += 1;
            st.conflicts = 0;
            setSaveStatus("retrying");
            await new Promise((res) => setTimeout(res, Math.min(30_000, 2000 * 2 ** Math.min(st.fails, 4))));
            if (!st.alive) return;
            continue;
          }
          // Отказ по существу (422, 403, приостановка): операции не применить, экран возвращаем к черновику сервера.
          st.inflight = [];
          if (st.alive) {
            setSaveError(draftErrorText(e));
            setSaveStatus("idle");
            try {
              await reload(null);
            } catch {
              /* останется прежний вид */
            }
          }
          return;
        }
      }
    })();
    st.flight = run.finally(() => {
      st.flight = null;
      if (st.alive && st.pending.length) st.timer = setTimeout(() => void flush(), SAVE_DELAY_MS);
    });
    return st.flight;
  }, [api, reload]);

  /** Правка клиента: сразу на экране, на сервер через 800 мс после последней правки. */
  const edit = useCallback(
    (op: CompanyDraftOp) => {
      const st = r.current;
      if (!canWrite) return;
      // Набор текста в одном поле: одна операция с последним значением, а не по операции на каждую букву.
      const last = st.pending[st.pending.length - 1];
      if (op.op === "set_text" && last && (last.op === "set_text" || last.op === "add") && last.field === op.field && last.item_id === op.item_id) {
        st.pending[st.pending.length - 1] = { ...last, value: op.value };
      } else st.pending.push(op);
      setView((v) => (v ? applyOps(v, [op]) : v));
      setSaveStatus("saving");
      setSaveError(null);
      if (st.timer) clearTimeout(st.timer);
      if (!st.flight) st.timer = setTimeout(() => void flush(), SAVE_DELAY_MS);
    },
    [canWrite, flush],
  );

  /** Дождаться всех сохранений (кнопка «Дополнить позже», уход со страницы). */
  const flushAll = useCallback(async () => {
    const st = r.current;
    while (st.pending.length || st.flight) await flush();
  }, [flush]);

  /** Подтверждение (раздел 8.3): несохраненные правки уходят в том же запросе, 409 не повторяется. */
  const confirm = useCallback(
    async (seen: string[]): Promise<ConfirmOutcome> => {
      const st = r.current;
      if (st.timer) {
        clearTimeout(st.timer);
        st.timer = null;
      }
      while (st.flight) await st.flight;
      const ops = st.pending;
      st.pending = [];
      try {
        const result = await api.confirmCompanyProfile({ version: st.version, seen_version: st.seenVersion, ops, seen });
        setSaveStatus("saved");
        setSaveError(null);
        try {
          await reload(null);
        } catch {
          /* итог подтверждения уже есть; вид обновится при следующем открытии */
        }
        return { kind: "ok", result };
      } catch (e) {
        // Подтверждение одной транзакцией: при отказе ничего не записано, правки возвращаются в очередь автосохранения.
        st.pending = [...ops, ...st.pending];
        if (e instanceof ApiRequestError && e.status === 409 && e.code === "version_conflict") {
          try {
            await reload(e.data.new_items && e.data.new_items.length ? e.data.new_items : "diff");
          } catch {
            /* подсветки не будет, сообщение останется */
          }
          if (st.pending.length) st.timer = setTimeout(() => void flush(), SAVE_DELAY_MS);
          return { kind: "conflict" };
        }
        if (e instanceof ApiRequestError && e.status === 409 && e.code === "field_changed" && e.data.field) {
          return { kind: "field_changed", field: e.data.field, brief_value: e.data.brief_value ?? "", draft_value: e.data.draft_value ?? "" };
        }
        if (st.pending.length) st.timer = setTimeout(() => void flush(), SAVE_DELAY_MS);
        return { kind: "error", text: draftErrorText(e) };
      }
    },
    [api, reload, flush],
  );

  // Первая загрузка; у клиента без запуска изучения редактор запускает его сам (раздел 3), наблюдатель и поддержка нет.
  useEffect(() => {
    const st = r.current;
    st.alive = true;
    (async () => {
      try {
        const s = await fetchState();
        if (!st.alive) return;
        show(s, null);
        setLoad({ status: "ready" });
        if (s.analysis.status === "not_started" && canWrite && !st.started) {
          st.started = true;
          try {
            await api.startCompanyProfile();
            if (st.alive) await reload(null);
          } catch (e) {
            if (!st.alive) return;
            if (e instanceof ApiRequestError && e.code === "service_hold") setStartNote("Работа по проекту приостановлена: сайт сейчас не изучаем. Заполнить сведения можно и сейчас.");
            else if (!(e instanceof ApiRequestError && (e.status === 429 || e.status === 501))) setStartNote("Не получилось начать изучение сайта. Заполните сведения сами, а сайт мы проверим позже.");
          }
        }
        if (st.alive && isRunning(r.current.server)) schedulePoll();
      } catch (e) {
        if (!st.alive) return;
        if (e instanceof ApiRequestError && e.status === 404 && e.code === "feature_off") setLoad({ status: "off" });
        else setLoad({ status: "error", error: e });
      }
    })();
    return () => {
      st.alive = false;
      if (st.poll) clearTimeout(st.poll);
      if (st.timer) clearTimeout(st.timer);
      // Уход со страницы с несохраненными правками: отправляем без ожидания ответа.
      if (st.pending.length && !st.flight) void api.patchCompanyDraft(st.version, st.pending).catch(() => undefined);
    };
    // Повторная загрузка только по смене API (проект): правки текущего проекта не переносятся в другой.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api]);

  // Опрос возобновляется, если повторная загрузка (обновление с сайта) снова показала идущее изучение.
  useEffect(() => {
    if (isRunning(view) && !r.current.poll) schedulePoll();
  }, [view, schedulePoll]);

  // Закрытие вкладки с правками, которые еще не ушли: браузер переспросит.
  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      const st = r.current;
      if (!st.pending.length && !st.inflight.length) return;
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, []);

  /** Принять или отклонить предложения повторного обхода (раздел 6.4): принятое сразу пишется в анкету. null: удалось. */
  const decide = useCallback(
    async (ids: string[], accept: boolean): Promise<string | null> => {
      await flushAll();
      const st = r.current;
      try {
        const res = await api.decideCompanyChanges(st.version, ids, accept);
        st.version = res.version;
        await reload(null);
        return null;
      } catch (e) {
        if (e instanceof ApiRequestError && e.status === 409 && e.code === "version_conflict") {
          await reload("diff").catch(() => undefined);
          return "Сведения изменились, пока вы смотрели список. Проверьте и нажмите еще раз.";
        }
        return draftErrorText(e);
      }
    },
    [api, flushAll, reload],
  );

  /** «Обновить информацию с сайта» (раздел 6.4): новая проверка с прежними лимитами. Текст итога для экрана. */
  const refresh = useCallback(async (): Promise<string> => {
    try {
      const res = await api.refreshCompanyProfile();
      await reload(null).catch(() => undefined);
      return res.status === "running" ? "Сайт уже изучаем. Новое придет предложениями: вы примете или отклоните каждое" : "Начали проверку сайта. Новое придет предложениями: вы примете или отклоните каждое";
    } catch (e) {
      if (e instanceof ApiRequestError && e.status === 429) return refreshWaitText(e.data.retry_after);
      return draftErrorText(e).replace(/\.$/, "");
    }
  }, [api, reload]);

  const dirty = () => r.current.pending.length > 0 || r.current.inflight.length > 0;
  const retryLoad = useCallback(() => {
    setLoad({ status: "loading" });
    reload(null).then(
      () => setLoad({ status: "ready" }),
      (e) => setLoad(e instanceof ApiRequestError && e.code === "feature_off" ? { status: "off" } : { status: "error", error: e }),
    );
  }, [reload]);

  return { load, view, saveStatus, saveError, savedAt, fresh, clearFresh: () => setFresh(new Set()), startNote, edit, flushAll, confirm, decide, refresh, reload, retryLoad, dirty };
}
