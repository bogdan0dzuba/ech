import type { TestTag } from "../api/types";
import { Badge } from "./kit";

/** Слова метки «тестовый проект»: «Тест» без уточнения и два вида. */
export const TEST_TAGS: Record<"test" | TestTag, string> = { test: "Тест", training: "Тренировка", not_client: "Не клиент" };

/** Метки команды у сайта: тестовый, наш, кто ведет клиента, скрыт ли он от других администраторов. Одни и те же слова и цвета в списках и карточке; переключатель берет отсюда только «Тест» и «Скрыт», а кто ведет, пишет сам (решение 1692). */
export function SiteTags({ test, tag, internal, lead, hidden }: { test?: boolean; tag?: TestTag | null; internal?: boolean; lead?: string; hidden?: boolean }) {
  if (!test && !internal && !lead && !hidden) return null;
  return (
    <span className="site-tags">
      {test && <span className="badge plain site-test">{TEST_TAGS[tag ?? "test"]}</span>}
      {internal && <Badge tone="ok" plain>Наш сайт</Badge>}
      {lead && !internal && <Badge tone="accent" plain>Ведет {lead}</Badge>}
      {hidden && <Badge tone="warn" plain>Скрыт</Badge>}
    </span>
  );
}
