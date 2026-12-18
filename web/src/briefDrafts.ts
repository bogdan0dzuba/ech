// Несохраненные правки анкеты (Issue #694). Раздел анкеты сохраняется своей кнопкой; правки до сохранения жили только в
// состоянии экрана и молча пропадали при переходе в меню, обновлении страницы и истекшем сеансе (возврат на /brief после
// входа, #575). Теперь введенное помнится в sessionStorage этой вкладки до сохранения раздела: на сервер не уходит,
// закрывается вместе с вкладкой, при выходе стирается. Ключ: пользователь, проект (клиент), раздел: правки одного проекта
// не появляются в другом, правки одного человека не показываются другому, вошедшему в той же вкладке.
// Для каждого поля помнится и сохраненное значение, от которого начали править (base): если раздел тем временем сохранили
// в другом месте, экран об этом скажет, а не заменит чужое молча.

import { BRIEF_TOTAL_LIMIT } from "./brief-fields";

const KEY = "echo.brief.drafts.v1";
/** Дольше суток правки не возвращаем: человек давно ушел, анкета могла сильно измениться. */
const TTL_MS = 24 * 60 * 60 * 1000;
/** Больше не храним: предел всей анкеты (BRIEF_TOTAL_LIMIT), он больше предела любого поля (до 5000, PR #796). Законный
 * ввод не режется, а текст длиннее предела поля сохраняется в черновике целиком: его покажет overLimitText у поля. */
const MAX_VALUE = BRIEF_TOTAL_LIMIT;

export type FieldDraft = { base: string; value: string };
export type SectionDraft = Record<string, FieldDraft>;
type Entry = { at: number; fields: SectionDraft };
type Store = Record<string, Entry>;

function storage(): Storage | null {
  try {
    return sessionStorage;
  } catch {
    return null;
  }
}

/** Владелец правок: пользователь и проект. */
export const draftOwner = (userId: string, clientId: string): string => `${userId}|${clientId}`;
const entryKey = (owner: string, section: string) => `${owner}|${section}`;

function read(nowMs: number): Store {
  const out: Store = {};
  let dropped = false;
  try {
    const raw = storage()?.getItem(KEY);
    if (!raw) return out;
    const v = JSON.parse(raw) as unknown;
    if (typeof v !== "object" || v === null) {
      write(out);
      return out;
    }
    for (const [k, e] of Object.entries(v as Record<string, unknown>)) {
      if (typeof e !== "object" || e === null) {
        dropped = true;
        continue;
      }
      const { at, fields } = e as { at?: unknown; fields?: unknown };
      if (typeof at !== "number" || nowMs < at || nowMs - at > TTL_MS || typeof fields !== "object" || fields === null) {
        dropped = true; // старая или испорченная запись: из вкладки ее тоже убираем, а не только не возвращаем
        continue;
      }
      const clean: SectionDraft = {};
      for (const [f, d] of Object.entries(fields as Record<string, unknown>)) {
        if (typeof d !== "object" || d === null) continue;
        const { base, value } = d as { base?: unknown; value?: unknown };
        if (typeof base === "string" && typeof value === "string") clean[f] = { base: base.slice(0, MAX_VALUE), value: value.slice(0, MAX_VALUE) };
      }
      if (Object.keys(clean).length > 0) out[k] = { at, fields: clean };
      else dropped = true;
    }
  } catch {
    // испорченная запись: как будто правок нет, и из вкладки ее убираем
    dropped = true;
  }
  if (dropped) write(out);
  return out;
}

function write(s: Store): void {
  try {
    const st = storage();
    if (!st) return;
    if (Object.keys(s).length === 0) st.removeItem(KEY);
    else st.setItem(KEY, JSON.stringify(s));
  } catch {
    // нет места или хранилище закрыто: правки живут только на экране, как раньше
  }
}

/** Правки раздела, оставленные в этой вкладке. Нет правок, старая или испорченная запись: null. */
export function loadSectionDraft(owner: string, section: string, nowMs: number = Date.now()): SectionDraft | null {
  return read(nowMs)[entryKey(owner, section)]?.fields ?? null;
}

/** Запомнить правки раздела. Пустой набор (все поля совпадают с сохраненным) снимает запись. */
export function saveSectionDraft(owner: string, section: string, fields: SectionDraft, nowMs: number = Date.now()): void {
  const s = read(nowMs);
  const k = entryKey(owner, section);
  if (Object.keys(fields).length === 0) {
    if (!(k in s)) return;
    delete s[k];
  } else {
    const clean: SectionDraft = {};
    for (const [f, d] of Object.entries(fields)) clean[f] = { base: d.base.slice(0, MAX_VALUE), value: d.value.slice(0, MAX_VALUE) };
    s[k] = { at: nowMs, fields: clean };
  }
  write(s);
}

/** Раздел сохранен или правки отменены: забыть их. */
export function clearSectionDraft(owner: string, section: string): void {
  saveSectionDraft(owner, section, {});
}

/** Есть ли в этой вкладке несохраненные правки анкеты (для экрана входа после истекшего сеанса). */
export function hasBriefDrafts(nowMs: number = Date.now()): boolean {
  return Object.keys(read(nowMs)).length > 0;
}

/** Вошел другой человек: правки прежнего в этой вкладке не храним. */
export function pruneBriefDrafts(userId: string, nowMs: number = Date.now()): void {
  const s = read(nowMs);
  const keep: Store = {};
  for (const [k, e] of Object.entries(s)) if (k.startsWith(`${userId}|`)) keep[k] = e;
  write(keep);
}

/** Выход и тесты: забыть все правки. */
export function clearBriefDrafts(): void {
  try {
    storage()?.removeItem(KEY);
  } catch {
    // ничего
  }
}
