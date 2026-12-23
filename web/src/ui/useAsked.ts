import { useEffect, useState } from "react";

/**
 * Вопрос «Отключить?» относится к тому подключению, которое было на экране, когда его задали (Issue #1206). Подключение
 * заменили или отключили в другом окне: вопрос закрывается, и нажать «Да» про новое подключение нельзя.
 * shown: версия подключения из ответа сервера (или то, что показано).
 */
export function useAsked(shown: string | null | undefined): [boolean, (open: boolean) => void] {
  const now = shown ?? null;
  const [asked, setAsked] = useState<{ what: string | null } | null>(null);
  const open = asked !== null && asked.what === now;
  useEffect(() => {
    if (asked && !open) setAsked(null); // вернулась прежняя версия: вопрос сам не открывается
  }, [asked, open]);
  return [open, (on) => setAsked(on ? { what: now } : null)];
}
