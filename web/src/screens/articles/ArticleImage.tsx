import { useEffect, useState } from "react";
import { useApi } from "../../api/context";

/** Картинка статьи из нашей базы. post: канал картинки, которую просил клиент, name тогда ее номер. Запрос идет с выбранным проектом вкладки, поэтому файл берется как Blob, а не адресом img. */
export function ArticleImage({ id, name, alt, width, height, post }: { id: string; name: string; alt: string; width: number; height: number; post?: string }) {
  const api = useApi();
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let alive = true;
    let made: string | null = null;
    setUrl(null);
    setFailed(false);
    (post ? api.getPostPicture(id, post, name) : api.getArticleMedia(id, name)).then(
      (blob) => {
        if (!alive) return;
        made = URL.createObjectURL(blob);
        setUrl(made);
      },
      () => alive && setFailed(true),
    );
    return () => {
      alive = false;
      if (made) URL.revokeObjectURL(made);
    };
  }, [api, id, name, post]);
  if (failed) return <p className="hint">Картинка не загрузилась. Подпись: {alt}</p>;
  if (!url) return <div className="hint" role="img" aria-label={alt} style={{ minHeight: 48 }}>Загружаем картинку…</div>;
  return <img src={url} alt={alt} width={width || undefined} height={height || undefined} loading="lazy" style={{ maxWidth: "100%", height: "auto" }} />;
}
