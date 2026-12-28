import type { PostChannel, PostFormat, PostResult, PostResults } from "./types";

const DAY_MS = 86400_000;
const day = (ago: number) => new Date(Date.now() - ago * DAY_MS).toISOString().slice(0, 10);
const post = (ago: number, title: string, format: PostFormat | null, over: Partial<PostResult> = {}): PostResult => ({
  title, url: `https://t.me/kuhni_primer/${100 - ago}`, day: day(ago), format, views: null, reactions: null, comments: null, reposts: null, visits: null,
  waiting: ago < 7, visits_waiting: ago < 9, ...over,
});
const formats = (numbers: Partial<Record<PostFormat, [PostChannel["formats"][number]["state"], number, number, number]>>): PostChannel["formats"] =>
  (["oshibka", "chek", "vopros", "vybor", "primer"] as const).map((format) => {
    const [state, posts, views, visits] = numbers[format] ?? ["test", 0, 0, 0];
    return { format, state, posts, views: posts ? views : null, visits: posts ? visits : null };
  });

/** Демо «Посты в соцсетях»: у Telegram вывод уже есть, у ВКонтакте постов мало. */
export function demoPostResults(some: boolean): PostResults {
  const channels: PostChannel[] = [
    {
      channel: "tg", basis: "visits",
      formats: formats({ oshibka: ["test", 5, 214, 6.2], chek: ["more", 6, 260, 14.5], vopros: ["less", 4, 190, 1.3], vybor: ["test", 4, 205, 5], primer: ["test", 2, 230, 8] }),
      posts: [
        post(2, "Как выбрать фасад кухни", "chek"),
        post(8, "Сколько стоит кухня на заказ", "vopros", { views: 188, reactions: 3 }),
        post(12, "Замер кухни: что проверить", "chek", { views: 271, reactions: 9, visits: 16 }),
        post(15, "Ошибки в планировке", "oshibka", { views: 220, reactions: 0, visits: 7 }),
        post(24, "Фурнитура: что важно", null, { views: 140, visits: 0 }),
      ],
    },
    {
      channel: "vk", basis: null, formats: formats({ vybor: ["test", 1, 95, 2] }),
      posts: [post(12, "Замер кухни: что проверить", "vybor", { url: "https://vk.com/wall-1_12", views: 95, reactions: 4, comments: 1, reposts: 0, visits: 2 })],
    },
  ];
  return { channels: some ? channels : [], age_days: 7, min_posts: 4, next: day(((new Date().getDay() + 6) % 7) - 7) };
}
