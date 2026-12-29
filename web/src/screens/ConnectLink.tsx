import { Link } from "react-router-dom";
import { useSessionOptional } from "../auth/session";
import { isSeat } from "../roles";

export const SEAT_CONNECT = "Этим занимается ваш менеджер Echo AI, от вас ничего не нужно.";

const STEP = /«Подключени|«Интеграци|[Пп]одключите|[Пп]одключить|[Вв]ыберите (?:ресурс|сайт|счетчик)|[Зз]апустите|выдайте|[Пп]роверьте выбор|войти|написано на/;

/** Причина «нет данных» клиенту, чей сайт ведет сотрудник: без предложений о том, что нажать в «Подключениях». */
export function useSeatText(): (text: string) => string {
  const state = useSessionOptional()?.state;
  const seat = state?.status === "ready" && isSeat(state.me);
  return (text) => {
    if (!seat) return text;
    const said = text.replace(/\s*\([^()]*(«Подключени|[Пп]одключите)[^()]*\)/g, "").replace("При подключении Google вы не выдали доступ к этому сервису", "Нет доступа к данным этого сервиса Google");
    const kept = said.split(/\.\s+/).filter((part) => !STEP.test(part)).join(". ");
    return kept ? (said.endsWith(".") ? kept.replace(/\.?$/, ".") : kept) : "Нет доступа к данным.";
  };
}

/** Ссылка на «Подключения» рядом с причиной «нет данных». Клиенту, чей сайт ведет сотрудник, настраивать там нечего: вместо ссылки говорим, кто это делает. */
export function ConnectLink({ lead, className }: { lead?: { to: string; label: string } | null; className?: string }) {
  const state = useSessionOptional()?.state;
  if (state?.status === "ready" && isSeat(state.me)) return <span className="small">{SEAT_CONNECT}</span>;
  return <Link className={className} to={lead?.to ?? "/connect"}>{lead?.label ?? "Открыть «Подключения»"}</Link>;
}
