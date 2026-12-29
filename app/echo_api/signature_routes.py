"""Подписи и призывы проекта: сохраненные шаблоны и правило каждой сети, /api/signatures (publishing/post_calls.py,
docs/SOCIAL-POSTS.md, раздел 1б). Меняет их тот же человек, что и посты (articles_routes.post_editor)."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api.api_routes import Current, current
from echo_api.articles_routes import _hold_owner, post_editor
from echo_api.database import get_db
from echo_api.models import Client, Site, now
from echo_api.publishing import crosspost, post_calls
from echo_api.publishing.content import audit
from echo_api.route_tools import reply

router = APIRouter(prefix="/api/signatures")


def _view(db: Session, client_id) -> dict:
    """Сети, куда посты уходят сами, и те, где подписи уже сохранены. every 0: ставится только вручную."""
    copied = db.scalar(select(Client.dzen_url).where(Client.id == client_id)) is not None
    out = []
    for channel in crosspost.CHANNELS:
        have, rule = post_calls.templates(db, client_id, channel), post_calls.rule(db, client_id, channel)
        on = crosspost.enabled(db, client_id, channel)
        if on or have or rule is not None:
            out.append({
                "channel": channel, "on": on, "to_dzen": channel == "tg" and copied,
                "templates": [{"id": str(t.id), "name": t.name, "text": t.text} for t in have],
                # template null: призыв написали прямо в посте, под именем он не сохранен
                "rule": {"text": rule.text, "every": rule.every,
                         "template": str(rule.template_id) if rule.template_id is not None else None}
                if rule is not None else None})
    return {"channels": out}


@router.get("")
def get_signatures(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return reply(_view(db, cur.client.id))


class SignatureBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    id: StrictStr | None = None  # null: новый шаблон
    name: StrictStr
    text: StrictStr
    every: StrictInt


@router.put("/{channel}")
def put_signature(channel: str, body: SignatureBody, cur: Current = Depends(post_editor),
                  db: Session = Depends(get_db)):
    if channel not in crosspost.CHANNELS:
        return reply({"error": "not_found"}, 404)
    _hold_owner(db, cur)
    cid = cur.client.id
    try:
        text = post_calls.clean(body.text, channel, db.scalar(select(Site.url).where(Site.client_id == cid)) or "")
        row = post_calls.save_template(db, cid, channel, body.id, body.name, text, body.every, user_id=cur.user.id,
                                       now=now())
    except post_calls.CallError as e:
        db.rollback()
        return reply({"error": e.code}, 400)
    audit(db, cid, "call_template_saved", role="client", user_id=cur.user.id, object_id=row.id, now=now(),
          channel=channel, every=body.every)  # текст в журнал не пишем
    db.commit()
    return reply(_view(db, cid))


@router.delete("/{channel}/rule")
def stop_rule(channel: str, cur: Current = Depends(post_editor), db: Session = Depends(get_db)):
    """Больше не ставить подпись самой. Шаблоны и подписи отдельных постов остаются."""
    if channel not in crosspost.CHANNELS:
        return reply({"error": "not_found"}, 404)
    _hold_owner(db, cur)
    post_calls.drop(db, cur.client.id, None, channel)
    audit(db, cur.client.id, "call_rule_off", role="client", user_id=cur.user.id, object_id=cur.client.id, now=now(),
          channel=channel)
    db.commit()
    return reply(_view(db, cur.client.id))


@router.delete("/{channel}/{template_id}")
def delete_signature(channel: str, template_id: str, cur: Current = Depends(post_editor),
                     db: Session = Depends(get_db)):
    _hold_owner(db, cur)
    if channel not in crosspost.CHANNELS or not post_calls.delete_template(db, cur.client.id, channel, template_id):
        db.rollback()
        return reply({"error": "not_found"}, 404)
    audit(db, cur.client.id, "call_template_removed", role="client", user_id=cur.user.id, object_id=cur.client.id,
          now=now(), channel=channel)
    db.commit()
    return reply(_view(db, cur.client.id))
