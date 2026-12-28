// Черновик «О компании» на экране (решение 935, раздел 8.3, пакет П3): загрузка, первый запуск изучения, опрос раз в
// 3 секунды, пока сайт изучается, автосохранение с задержкой 800 мс и подтверждение. Правки клиента лежат операциями
// (pending, затем inflight) и накладываются на последний ответ сервера: так 409 у автосохранения клиенту не виден
// (перечитали черновик, наложили свои операции, отправили снова), а 409 у подтверждения не повторяется сам.
import { useCallback, useEffect, useRef, useState } from "react";
import { expectedAccount } from "../../api/account";
import { useApi } from "../../api/context";
import { emitLeftUnsaved } from "../../api/events";
import { activeProject, onBeforeProjectSwitch } from "../../api/project";
import { ApiRequestError, type CompanyConfirmResult, type CompanyDraftOp, type CompanyProfileState } from "../../api/types";
import { briefErrorText } from "../../brief-fields";
import { applyOps, fieldLabel, fitSingle, refreshWaitText, valueLimit } from "../../companyForm";
import { errorText } from "../../errors";

export const SAVE_DELAY_MS = 800;
export const POLL_MS = 3000;
/** Подряд перечитать черновик после 409 у автосохранения, прежде чем отложить повтор. */
const CONFLICT_TRIES = 3;
/** Повторов сохранения при сбое сети после ухода со страницы: правки не теряются от одного обрыва. */
const UNMOUNTED_TRIES = 3;

export type SaveStatus = "idle" | "saving" | "saved" | "retrying";
export type LoadState = { status: "loading" } | { status: "off" } | { status: "error"; error: unknown } | { status: "ready" };
export type ConfirmOutcome =
  | { kind: "ok"; result: CompanyConfirmResult }
  | { kind: "conflict" }
  | { kind: "field_changed"; field: string; brief_value: string; draft_value: string }
  | { kind: "error"; text: string };

const isRunning = (s: CompanyProfileState | null) => s !== null && (s.analysis.status === "running" || s.analysis.status === "queued");
const itemIds = (s: CompanyProfileState | null) => new Set((s?.fields ?? []).flatMap((f) => f.items.map((i) => i.id)));

/** Напечатанное в открытых полях правками; пустые поля правкой не становятся. */
const typedOps = (typed: Readonly<Record<string, CompanyDraftOp>>) =>
  Object.values(typed).flatMap((op) => (op.value?.trim() ? [{ ...op, value: op.value.trim() }] : []));

/** Текст отказа записи черновика (PATCH и подтверждение) для клиента. */
export function draftErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "service_hold") return "Работа по проекту приостановлена, изменения сейчас не сохраняются. Подробности в «Обзоре».";
    if (e.code === "editor_only") return "Менять сведения о компании может владелец или редактор проекта.";
    if (e.code === "support_read_only") return "В режиме поддержки сведения только для просмотра.";
    if (e.code === "not_implemented") return "Сохранение пока не работает: функцию включают. Изменения на экране не потеряются, пока страница открыта.";
    if (e.status === 422) return briefErrorText(e);
  }
  return errorText(e);
}

/** 422 без имени поля: если в пачке есть значение длиннее предела, назвать поле и предел. */
function tooLongText(e: unknown, ops: CompanyDraftOp[]): string | null {
  if (!(e instanceof ApiRequestError) || e.status !== 422 || e.data.field) return null;
  const long = ops.find((o) => (o.value ?? "").length > valueLimit(o.field));
  return long ? `Поле «${fieldLabel(long.field)}»: слишком длинный текст, можно не больше ${valueLimit(long.field)} знаков. Сократите его, и мы сохраним.` : null;
}

/** Разбор отказа 422 по пачке операций (сервер применяет их по порядку одной записью): какие операции виноваты.
 * fix: набор текста длиннее предела, клиент исправит его в том же поле (держим на экране, не шлем); drop: остальное
 * виноватое (длинная новая строка, правка исчезнувшего элемента, недопустимое значение), его убираем; rest уходит
 * снова сразу. Пустой список виноватых: виноватого не узнать, пачка снимается целиком. */
export function split422(e: ApiRequestError, ops: CompanyDraftOp[], known: ReadonlySet<string>): { fix: CompanyDraftOp[]; drop: CompanyDraftOp[]; rest: CompanyDraftOp[]; text: string } {
  const field = e.data.field;
  const ofField = (o: CompanyDraftOp) => !field || o.field === field;
  let guilty: CompanyDraftOp[] = [];
  let text = draftErrorText(e);
  // too_long с маленьким пределом у поля с длинным текстом это предел числа строк (60 видимых, решение 967), а не знаков:
  // виновата новая строка клиента (id от кабинета, которого сервер еще не знает).
  const countLimit = e.code === "too_long" && !!field && !!e.data.limit && e.data.limit <= 100 && valueLimit(field) > 100;
  if (countLimit) {
    guilty = ops.filter((o) => o.field === field && (o.op === "add" || o.op === "set_text") && !!o.item_id && !known.has(o.item_id));
    text = `В поле «${fieldLabel(field as string)}» не больше ${e.data.limit} строк. Новая строка не сохранена: уберите лишнее и добавьте ее снова.`;
    return { fix: [], drop: guilty, rest: ops.filter((o) => !guilty.includes(o)), text };
  }
  if (e.code === "item_not_found") {
    const added = new Set(ops.filter((o) => o.op === "add" && o.item_id).map((o) => o.item_id as string));
    guilty = ops.filter((o) => ofField(o) && o.item_id && o.op !== "add" && !known.has(o.item_id) && !added.has(o.item_id));
    if (!guilty.length && field) guilty = ops.filter((o) => o.field === field && o.item_id && o.op !== "add");
    text = "Строку уже убрали или изменили в другом месте. Показываем сохраненное, остальные правки сохранены.";
  } else if (e.code === "too_long" || (!field && ops.some((o) => (o.value ?? "").length > valueLimit(o.field)))) {
    const limitOf = (o: CompanyDraftOp) => (field && e.data.limit && o.field === field ? e.data.limit : valueLimit(o.field));
    guilty = ops.filter((o) => ofField(o) && (o.value ?? "").length > limitOf(o));
    if (!guilty.length && field) guilty = ops.filter((o) => o.field === field && (o.op === "set_text" || o.op === "add"));
    const g = guilty[0];
    if (g) text = `Поле «${fieldLabel(g.field)}»: слишком длинный текст, можно не больше ${limitOf(g)} знаков. ${g.op === "set_text" ? "Сократите его, и мы сохраним." : "Строка не сохранена: добавьте ее короче."}`;
  } else if (field) {
    guilty = ops.filter((o) => o.field === field && o.op !== "rebase");
  }
  const long = e.code === "too_long" || (!field && guilty.length > 0 && e.code !== "item_not_found");
  const fix = long ? guilty.filter((o) => o.op === "set_text") : [];
  const drop = guilty.filter((o) => !fix.includes(o));
  return { fix, drop, rest: ops.filter((o) => !guilty.includes(o)), text };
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
  /** Открытые поля «Дополнить» и «Свой вариант»: напечатанное живет здесь, а не в поле, чтобы подтверждение, уход с
   * экрана и смена проекта забирали его сами, без нажатия «Добавить» (№1778). Ключ называет поле и его место. */
  const [typed, setTyped] = useState<Readonly<Record<string, CompanyDraftOp>>>({});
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
    /** Проект вкладки при открытии экрана: правки пишутся только в него (после смены проекта заголовок уже другой). */
    project: null as string | null,
    /** Чей был экран: от имени другого человека, вошедшего в этой вкладке, правки не пишем и ему о них не говорим. */
    account: null as string | null,
    /** Запись кончилась ошибкой уже после смены проекта: об этих правках плашку показал клиент API. */
    told: false,
    /** Идет подтверждение: автосохранение ждет его, а не шлет PATCH со старой версией. */
    confirming: null as Promise<unknown> | null,
    /** Сервер не умеет сохранять (501 до пакета П2): правки остаются на экране, автосохранение не повторяется. */
    noSave: false,
    /** Последний круг сохранения кончился отказом по существу (422 и т.п.): flushAll не крутится по кругу. */
    failed: false,
    /** Набор текста, отвергнутый как слишком длинный: на экране, но не уходит, пока клиент его не исправит. */
    held: [] as CompanyDraftOp[],
    heldText: null as string | null,
    /** То же, что `typed`: для обработчиков вне отрисовки. */
    typed: {} as Readonly<Record<string, CompanyDraftOp>>,
  });
  const putTyped = (next: Readonly<Record<string, CompanyDraftOp>>) => {
    r.current.typed = next;
    setTyped(next);
  };
  /** Напечатать в открытом поле; null закрывает его без записи. */
  const type = useCallback((key: string, op: CompanyDraftOp | null) => {
    const { [key]: _old, ...rest } = r.current.typed;
    putTyped(op ? { ...rest, [key]: op } : rest);
  }, []);
  const mine = () => activeProject() === r.current.project && expectedAccount() === r.current.account;
  /** Проект вкладки сменили раньше, чем правки ушли: в чужой черновик их не пишем, о потере скажет плашка Layout (Issue #1269). */
  const abandon = () => {
    const st = r.current;
    st.inflight = [];
    st.pending = [];
    if (st.project && !st.told && expectedAccount() === st.account) emitLeftUnsaved(st.project);
  };

  /** Принять ответ сервера в память. Ответ старше уже известной версии (опрос ушел до сохранения, а пришел после)
   * не принимается: иначе он откатил бы сохраненный ввод на экране и версию для следующего PATCH. */
  const adopt = useCallback((s: CompanyProfileState): boolean => {
    const st = r.current;
    if (st.server && s.version < st.version) return false;
    st.server = s;
    st.version = s.version;
    st.seenVersion = s.version;
    // Пока человек печатал свое описание, пришло описание с сайта: правка в очереди заменяет его, а не идет вторым.
    st.inflight = fitSingle(st.inflight, s);
    st.pending = fitSingle(st.pending, s);
    return true;
  }, []);

  /** Новый ответ сервера на экран: свои несохраненные операции поверх, новые элементы подсвечены. */
  const show = useCallback((s: CompanyProfileState, highlight: Iterable<string> | "diff" | null) => {
    const st = r.current;
    const before = itemIds(st.server);
    if (!adopt(s)) return;
    setView(applyOps(s, [...st.inflight, ...st.held, ...st.pending]));
    setSavedAt(s.saved_at);
    if (highlight === "diff") {
      if (before.size > 0) {
        const added = [...itemIds(s)].filter((id) => !before.has(id));
        if (added.length) setFresh(new Set(added));
      }
    } else if (highlight) setFresh(new Set(highlight));
  }, [adopt]);

  const fetchState = useCallback(() => Promise.resolve().then(() => api.getCompanyProfile()), [api]);

  const reload = useCallback(
    async (highlight: Iterable<string> | "diff" | null = "diff") => {
      const s = await fetchState();
      // После ухода со страницы экрана нет, но сохранение еще может идти: версия ему нужна.
      if (r.current.alive) show(s, highlight);
      else adopt(s);
      return s;
    },
    [fetchState, show, adopt],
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
    if (st.confirming) return st.confirming.then(() => undefined);
    if (st.pending.length === 0 || st.noSave) return Promise.resolve();
    st.inflight = st.pending;
    st.pending = [];
    st.failed = false;
    setSaveStatus("saving");
    const run = (async () => {
      let splitText: string | null = null; // снятая отказом 422 правка: текст остается и после сохранения остальных
      for (;;) {
        if (!mine()) return abandon();
        try {
          const sent = st.inflight;
          const res = await api.patchCompanyDraft(st.version, sent);
          st.version = res.version;
          st.seenVersion = res.version;
          st.inflight = [];
          st.conflicts = 0;
          st.fails = 0;
          // Сохраненное теперь часть черновика сервера: id новых элементов известны разбору отказа 422 (split422).
          if (st.server) st.server = { ...applyOps(st.server, sent), version: res.version };
          if (st.alive) {
            setSavedAt(res.saved_at || new Date().toISOString());
            setSaveError(splitText);
            setSaveStatus(st.pending.length ? "saving" : "saved");
          }
          return;
        } catch (e) {
          st.told = !mine();
          if (e instanceof ApiRequestError && e.status === 409 && e.code === "version_conflict") {
            // Черновик поменялся (фоновое наложение фактов или другая вкладка): перечитать и наложить свои операции заново.
            // Много раз подряд: пауза перед следующим кругом, клиент видит «Не сохранилось, повторяем».
            st.conflicts += 1;
            if (st.conflicts > CONFLICT_TRIES) {
              setSaveStatus("retrying");
              await new Promise((res) => setTimeout(res, Math.min(30_000, 2000 * 2 ** Math.min(st.conflicts - CONFLICT_TRIES, 4))));
              if (!st.alive && mine()) return;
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
          if (retriable && (st.alive || st.fails < UNMOUNTED_TRIES)) {
            st.fails += 1;
            st.conflicts = 0;
            setSaveStatus("retrying");
            await new Promise((res) => setTimeout(res, Math.min(30_000, 2000 * 2 ** Math.min(st.fails, 4))));
            continue;
          }
          st.failed = true;
          // 501 (сервер до пакета П2) и 422 (значение не принято): ввод клиента остается на экране и в очереди, текст
          // называет причину. 501 больше не повторяем; после 422 повтор с ближайшей правкой (исправленный текст
          // заменяет прежний в той же операции).
          if (e instanceof ApiRequestError && e.status === 501) {
            st.noSave = true;
            st.pending = [...st.inflight, ...st.pending];
            st.inflight = [];
            if (st.alive) {
              setSaveError(draftErrorText(e));
              setSaveStatus("idle");
            }
            return;
          }
          // 422: виноватую операцию снимаем (или держим на экране, если это набор текста, который клиент сократит),
          // остальные правки пачки уходят снова сразу. Иначе одна отвергнутая операция стопорила бы все следующие.
          if (e instanceof ApiRequestError && e.status === 422) {
            const known = new Set((st.server?.fields ?? []).flatMap((f) => f.items.map((i) => i.id)));
            const { fix, drop, rest, text } = split422(e, st.inflight, known);
            if (fix.length || drop.length) {
              st.held = [...st.held, ...fix];
              if (fix.length) st.heldText = text;
              st.inflight = rest;
              splitText = text;
              if (st.alive) setSaveError(text);
              if (drop.length) await reload(null).catch(() => undefined); // снятое пропадает с экрана
              if (rest.length) {
                st.failed = false;
                continue;
              }
              st.failed = !!fix.length;
              if (st.alive) setSaveStatus("idle");
              return;
            }
          }
          // Отказ по существу (403, приостановка): операции не применить, экран возвращаем к черновику сервера.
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
      if (!st.pending.length || st.noSave || st.failed) return;
      if (st.alive) st.timer = setTimeout(() => void flush(), SAVE_DELAY_MS);
      else if (!mine()) abandon();
      else void flush(); // ушли со страницы, пока шло сохранение: правки, сделанные за это время, тоже уходят
    });
    return st.flight;
  }, [api, reload]);

  /** Правка клиента: сразу на экране, на сервер через 800 мс после последней правки. */
  const edit = useCallback(
    (raw: CompanyDraftOp) => {
      const st = r.current;
      if (!canWrite) return;
      const [op] = fitSingle([raw], st.server);
      if (!op) return;
      // Набор текста в одном элементе: одна операция с последним значением, а не по операции на каждую букву. Ищем
      // по всей очереди: после отказа 422 исправленный текст заменяет непринятый, а не идет за ним следом.
      // Исправление отвергнутого длинного текста: операция возвращается в очередь с новым значением.
      if (op.op === "set_text") {
        const h = st.held.findIndex((p) => p.field === op.field && p.item_id === op.item_id);
        if (h >= 0) {
          st.pending.push({ ...st.held[h], value: op.value });
          st.held.splice(h, 1);
          if (!st.held.length) st.heldText = null;
          setView((v) => (v ? applyOps(v, [op]) : v));
          if (st.noSave) return;
          setSaveStatus("saving");
          setSaveError(null);
          if (st.timer) clearTimeout(st.timer);
          st.failed = false;
          if (!st.flight && !st.confirming) st.timer = setTimeout(() => void flush(), SAVE_DELAY_MS);
          return;
        }
      }
      // Строку в этой же очереди убрали: новый текст идет после, а не внутрь прежней правки.
      const after = st.pending.reduce((last, p, n) => (p.op === "remove" && p.field === op.field && p.item_id === op.item_id ? n : last), -1);
      // Выбор в вопросе несет весь выбор целиком: последний заменяет прежний в очереди.
      const same =
        op.op === "set_text"
          ? st.pending.findIndex((p, n) => n > after && (p.op === "set_text" || p.op === "add") && p.field === op.field && p.item_id === op.item_id)
          : op.op === "choose"
            ? st.pending.findIndex((p) => p.op === "choose" && p.field === op.field)
            : -1;
      if (same >= 0) st.pending[same] = { ...st.pending[same], value: op.value };
      else st.pending.push(op);
      setView((v) => (v ? applyOps(v, [op]) : v));
      if (st.noSave) return; // текст «Сохранение пока не работает» остается, правка на экране
      setSaveStatus("saving");
      setSaveError(null);
      if (st.timer) clearTimeout(st.timer);
      if (!st.flight && !st.confirming) st.timer = setTimeout(() => void flush(), SAVE_DELAY_MS);
    },
    [canWrite, flush],
  );

  /** Напечатанное без «Добавить» становится обычной правкой: одно поле (кнопка «Добавить») или все открытые. */
  const takeTyped = useCallback((key?: string) => {
    const all = r.current.typed;
    const ops = typedOps(key === undefined ? all : all[key] ? { [key]: all[key] } : {});
    if (key === undefined) putTyped({});
    else type(key, null);
    ops.forEach(edit);
  }, [edit, type]);

  /** Дождаться всех сохранений (кнопка «Дополнить позже», уход со страницы). */
  const flushAll = useCallback(async () => {
    const st = r.current;
    if (mine()) takeTyped();
    st.failed = false;
    while (st.flight || st.confirming || (st.pending.length && !st.noSave && !st.failed && mine())) await flush();
  }, [flush, takeTyped]);

  /** Подтверждение (раздел 8.3): несохраненные правки уходят в том же запросе, 409 не повторяется. */
  const confirmRun = useCallback(
    async (seen: string[]): Promise<ConfirmOutcome> => {
      const st = r.current;
      if (st.timer) {
        clearTimeout(st.timer);
        st.timer = null;
      }
      while (st.flight) await st.flight;
      if (!mine()) return { kind: "error", text: "Проект сменили в этой вкладке: откройте его снова и подтвердите." };
      // Отвергнутый длинный текст еще не исправлен: подтверждать без него нельзя, клиент решил его записать.
      if (st.held.length) return { kind: "error", text: st.heldText ?? "Сократите слишком длинный текст, затем подтвердите." };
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
          return { kind: "conflict" };
        }
        if (e instanceof ApiRequestError && e.status === 409 && e.code === "field_changed" && e.data.field) {
          return { kind: "field_changed", field: e.data.field, brief_value: e.data.brief_value ?? "", draft_value: e.data.draft_value ?? "" };
        }
        return { kind: "error", text: tooLongText(e, ops) ?? draftErrorText(e) };
      }
    },
    [api, reload],
  );

  /** Подтверждение одно за раз; правки во время него ждут его и уходят после (не PATCH со старой версией). */
  const confirm = useCallback(
    async (seen: string[]): Promise<ConfirmOutcome> => {
      const st = r.current;
      if (st.confirming) return { kind: "error", text: "Подтверждение уже идет." };
      if (mine()) takeTyped();
      const p = confirmRun(seen);
      st.confirming = p;
      try {
        return await p;
      } finally {
        st.confirming = null;
        if (st.alive && st.pending.length && !st.noSave && !st.timer) st.timer = setTimeout(() => void flush(), SAVE_DELAY_MS);
      }
    },
    [confirmRun, flush, takeTyped],
  );

  // Первая загрузка; у клиента без запуска изучения редактор запускает его сам (раздел 3), наблюдатель и поддержка нет.
  useEffect(() => {
    const st = r.current;
    st.alive = true;
    // Не при отрисовке: проект вкладки меняется вместе с экранами (session.tsx, Issue #623), и во время отрисовки он прежний.
    st.project = activeProject();
    st.account = expectedAccount();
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
      st.pending.push(...fitSingle(typedOps(st.typed), st.server)); // напечатанное без «Добавить» уходит вместе с правками
      putTyped({});
      // Уход со страницы с несохраненными правками: отправляем без ожидания (тем же циклом, с 409 и повтором), но только
      // в свой проект; если сохранение уже идет, его finally отправит и эти правки.
      if (st.pending.length && !st.flight && !st.noSave) {
        if (mine()) void flush();
        else abandon();
      }
    };
    // Повторная загрузка только по смене API (проект): правки текущего проекта не переносятся в другой.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api]);

  // Смена проекта в этой вкладке: сначала дописать свои правки со старым проектом (session.switchProject ждет до 3 с).
  useEffect(() => onBeforeProjectSwitch(() => (mine() ? flushAll() : Promise.resolve())), [flushAll]);

  // Опрос возобновляется, если повторная загрузка (обновление с сайта) снова показала идущее изучение.
  useEffect(() => {
    if (isRunning(view) && !r.current.poll) schedulePoll();
  }, [view, schedulePoll]);

  // Закрытие вкладки с правками, которые еще не ушли: браузер переспросит.
  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      const st = r.current;
      if (!st.pending.length && !st.inflight.length && !st.held.length && !typedOps(st.typed).length) return;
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
        // Решение 967: предложение устарело (значения, которое оно меняет, в анкете уже нет) или поле изменили в
        // другом месте. Список и черновик перечитываются, клиент решает заново.
        if (e instanceof ApiRequestError && e.status === 409 && (e.code === "change_stale" || e.code === "field_changed")) {
          await reload("diff").catch(() => undefined);
          return e.code === "change_stale"
            ? "Это предложение устарело: значение уже изменили. Список обновлен."
            : "Это поле изменили в другом месте, пока вы смотрели список. Список обновлен, проверьте еще раз.";
        }
        return draftErrorText(e);
      }
    },
    [api, flushAll, reload],
  );

  /** «Заполнить с сайта» (раздел 6.4): новая проверка с прежними лимитами. Текст итога для экрана. */
  const refresh = useCallback(async (): Promise<string> => {
    try {
      const res = await api.refreshCompanyProfile();
      await reload(null).catch(() => undefined);
      return res.status === "running" ? "Сайт уже изучаем. Новое придет предложениями: вы примете или отклоните каждое" : "Начали проверку сайта. Новое придет предложениями: вы примете или отклоните каждое";
    } catch (e) {
      if (e instanceof ApiRequestError && e.status === 429) return refreshWaitText(e.data.retry_after, e.data.last_run_at);
      return draftErrorText(e).replace(/\.$/, "");
    }
  }, [api, reload]);

  const dirty = () => r.current.pending.length > 0 || r.current.inflight.length > 0 || r.current.held.length > 0 || typedOps(r.current.typed).length > 0;
  const retryLoad = useCallback(() => {
    setLoad({ status: "loading" });
    reload(null).then(
      () => setLoad({ status: "ready" }),
      (e) => setLoad(e instanceof ApiRequestError && e.code === "feature_off" ? { status: "off" } : { status: "error", error: e }),
    );
  }, [reload]);

  return { load, view, saveStatus, saveError, savedAt, fresh, clearFresh: () => setFresh(new Set()), startNote, edit, typed, type, takeTyped, flushAll, confirm, decide, refresh, reload, retryLoad, dirty };
}
