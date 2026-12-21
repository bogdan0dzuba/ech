"""Анонсы из текста новой статьи. Без запросов к модели и внешних действий."""
import re

import check_articles as checks


def selected_channels(brief: str) -> list[str]:
    available = checks.brief_channels(brief)
    return [code for code in ("tg", "threads", "vk", "dzen", "max", "ok") if code in available]


def render_variant(stem: str, channel: str, title: str, body: str) -> str:
    """Берем вводные абзацы статьи, сохраняя факты и единственную метку ссылки."""
    if channel not in checks.CHANNEL_LIMITS:
        raise ValueError("неизвестный канал")
    paragraphs = []
    for part in re.split(r"\n\s*\n", body.strip()):
        part = re.sub(r"(?m)^#+\s+.*$", "", part).strip()
        if re.search(r"https?://|www\.", part, re.I):
            continue
        part = re.sub(r"\*\*(.*?)\*\*", r"\1", part)
        if part and not re.search(r"[|\[\]<>]", part) and not re.search(r"(?i)купить|заказать|рубл|₽|\$", part):
            paragraphs.append(part)
    if len(title.encode("utf-16-le")) // 2 > 100:
        raise ValueError("заголовок длиннее допустимой зацепки")
    if channel == "threads" and checks.threads_size(title) > 260:
        raise ValueError("заголовок длиннее допустимого для Threads")
    text = title
    for part in paragraphs:
        # Берем целые предложения, не обрезая слова и числа.
        for sentence in re.split(r"(?<=[.!?])\s+", part):
            if not sentence or sentence.startswith(("-", "*", "`")):
                continue
            candidate = text + "\n\n" + sentence
            size = checks.threads_size(candidate) if channel == "threads" else len(candidate.encode("utf-16-le")) // 2
            reserve = 240 if channel == "threads" else 500
            if size > checks.CHANNEL_LIMITS[channel] - reserve:
                continue
            text = candidate
            if len(text) >= 230:
                break
        if len(text) >= 230:
            break
    if len(text) < 110:
        raise ValueError("недостаточно текста для анонса")
    return f"---\narticle: {stem}\nchannel: {channel}\n---\n{text}\n\n{{{{article_url}}}}\n"


def write_variants(path, channels, title, body, written, brief="", cfg=None):
    """Создает независимые варианты. Возвращает файлы и предупреждения по пропущенным каналам."""
    result, warnings = [], []
    for channel in channels:
        target = path.parent / "channels" / f"{path.stem}.{channel}.md"
        created = False
        try:
            text = render_variant(path.stem, channel, title, body)
            if cfg is not None:
                art = checks.Doc(path, path.name, {"channels": "site, " + ", ".join(channels), "title": title}, body, body)
                client = checks.Client("client", path.parent, articles=[art], brief=brief, brief_text=brief)
                client.forbidden, client.forbidden_unparsed = checks.banned_phrases(brief)
                doc = checks.Doc(target, target.name, {"article": path.stem, "channel": channel},
                                 text.split("---\n", 2)[2], text)
                findings = []
                checks.check_variant(doc, client, cfg, findings)
                if any(f.level == "error" for f in findings):
                    raise ValueError("проверка варианта не пройдена")
            target.parent.mkdir(exist_ok=True)
            if target.parent.is_symlink():
                raise ValueError("каталог каналов является ссылкой")
            with target.open("x", encoding="utf-8", newline="\n") as f:
                created = True
                written.append(target)
                f.write(text)
            result.append(target)
        except (ValueError, OSError):
            if created:
                target.unlink(missing_ok=True)
            warnings.append(f"{path.stem}: анонс {channel} не подготовлен, проверьте текст и путь")
    return result, warnings
