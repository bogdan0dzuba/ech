// Одно следующее действие для сотрудника: «Обзор» и «Подключения» называют то же, что строка «Моих сайтов» (Issue #1206, замечания 16 и 24).
// Выбирает сервер (sites_overview.py), слова и адрес в siteNext.ts. Клиенту эти экраны говорят прежнее.
import { useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import type { Me, SiteSummary } from "../api/types";
import { connectionMark } from "../siteSetup";
import { brokenService, ownStep, type SiteStep, siteStep } from "./siteNext";
import { readOnly } from "../roles";

/** off: не сотрудник или ответ не получен, экран решает сам по прежним правилам. mine: дело за этим сотрудником, а не за клиентом или сборкой.
 * code: шаг сервера или service_broken, если своего дела у сотрудника нет, а подключение сломано. */
export type NextStep = { status: "off" } | { status: "loading" } | { status: "ready"; code: string; group: SiteSummary["group"]; mine: boolean; step: SiteStep };

export const isStaff = (me: Me): boolean => me.platform_role !== "client" && !readOnly(me);

/** Заголовок шага: один на «Подключениях» и в «Дальше» на «Обзоре». ok с кнопкой: все работает, но есть что улучшить. */
export function stepTitle({ group, mine, code, step }: Extract<NextStep, { status: "ready" }>): string {
  if (group === "stopped") return "Работы остановлены";
  if (step.title) return step.title;
  if (mine) return step.action ? "Что сделать сейчас" : "Что мешает сейчас";
  return code === "ok" && step.action ? "Срочных дел нет" : "Сейчас от вас ничего не нужно";
}

const LATE_MS = 8000;
const NOTHING: readonly (string | null)[] = [];

/** Сколько раз известная часть сменилась. Первый ответ карточки (null: еще грузится) сменой не считается: сводка и так только что прочитана. */
function useChanges(parts: readonly (string | null)[]): number {
  const known = useRef<(string | null)[]>([]);
  const [count, setCount] = useState(0);
  const now = JSON.stringify(parts);
  useEffect(() => {
    const next = JSON.parse(now) as (string | null)[];
    const moved = next.some((v, i) => v !== null && (known.current[i] ?? null) !== null && known.current[i] !== v);
    known.current = next.map((v, i) => v ?? known.current[i] ?? null);
    if (moved) setCount((n) => n + 1);
  }, [now]);
  return count;
}

/** parts: что еще меняет ответ (ход настройки, каналы). Пока новый ответ идет или не пришел, остается прежний: шаг не мигает. */
export function useNextStep(me: Me, parts: readonly (string | null)[] = NOTHING): NextStep {
  const api = useApi();
  const project = me.projects?.find((p) => p.id === me.client.id);
  const on = isStaff(me) && project !== undefined;
  const id = me.client.id;
  const [got, setGot] = useState<{ id: string; row: SiteSummary | null } | null>(null);
  const changes = useChanges(parts);
  const seen = `${id}|${changes}|${connectionMark(me)}|${JSON.stringify(me.site ?? null)}`;
  const last = useRef(0);
  useEffect(() => {
    if (!on) return;
    const mine = ++last.current;
    const set = (row: SiteSummary | null) => {
      if (mine === last.current) setGot((old) => (row === null && old?.id === id ? old : { id, row }));
    };
    // Ответ завис: экран показывает прежний порядок и раскрытую строку, а не ждет без конца; поздний ответ его еще сменит
    const late = setTimeout(() => set(null), LATE_MS);
    new Promise<SiteSummary | null>((resolve) => resolve(api.siteSummary(id))).then((row) => set(row?.id === id ? row : null), () => set(null)).finally(() => clearTimeout(late));
    return () => {
      clearTimeout(late);
      last.current++;
    };
  }, [api, id, on, seen]);
  if (!on || !project) return { status: "off" };
  if (got?.id !== id) return { status: "loading" };
  if (!got.row) return { status: "off" };
  const broken = brokenService(got.row) !== undefined;
  return { status: "ready", code: broken ? "service_broken" : got.row.next.code, group: got.row.group, mine: broken || ownStep(got.row), step: siteStep(got.row, project, me) };
}
