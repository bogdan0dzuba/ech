"""Согласие владельца на автопубликацию новых материалов VK и Threads."""
import hashlib
import json
import os
import re

from sqlalchemy import and_, select

from echo_api import service_hold
from echo_api.models import Article, AuditLog, Client, Connection, Membership, Publication, Site, SocialAutopost

PROVIDERS = {"vk": "vk_wall", "threads": "threads"}
FLAGS = {"vk": "ECHO_VK_AUTOPOST", "threads": "ECHO_THREADS_AUTOPOST"}
CONSENT_VERSION = "social-v1"


class ConsentError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _target(channel, row, now):
    if (row is None or row.status != "active" or not row.access_token_enc or not row.expires_at
            or row.expires_at <= now):
        return None
    uid = row.provider_uid or ""
    if channel == "vk":
        if not re.fullmatch(r"[1-9][0-9]{0,18}", uid) or int(uid) >= 2**63 or row.scopes != "wall":
            return None
    elif channel == "threads":
        if not re.fullmatch(r"[0-9]{1,32}", uid) or not {"threads_basic", "threads_content_publish"}.issubset(
                set((row.scopes or "").split())):
            return None
    else:
        return None
    return channel + ":" + uid


def _state(db, client_id, channel, now, *, lock=False):
    if channel not in PROVIDERS:
        raise ConsentError("unknown_channel")
    cq = select(Client).where(Client.id == client_id)
    sq = select(Site).where(Site.client_id == client_id)
    rq = select(Connection).where(Connection.client_id == client_id, Connection.provider == PROVIDERS[channel])
    if lock:
        cq, sq, rq = (q.with_for_update().execution_options(populate_existing=True) for q in (cq, sq, rq))
    client, site, row = (db.scalar(q) for q in (cq, sq, rq))
    target = _target(channel, row, now)
    if client is None or site is None or not site.url:
        target = None
    data = [CONSENT_VERSION, str(row.id) if row else None, row.updated_at.isoformat() if row else None,
            hashlib.sha256(row.access_token_enc).hexdigest() if row and row.access_token_enc else None,
            row.scopes if row else None, row.expires_at.isoformat() if row and row.expires_at else None,
            str(site.id) if site else None, site.url if site else None,
            site.updated_at.isoformat() if site else None, target]
    version = CONSENT_VERSION + ":" + hashlib.sha256(json.dumps(data, ensure_ascii=True).encode()).hexdigest()
    consent = db.get(SocialAutopost, (client_id, channel), populate_existing=True)
    enabled = bool(target and consent and consent.connection_id == row.id
                   and consent.connection_updated_at == row.updated_at and consent.site_id == site.id
                   and consent.site_url == site.url and consent.target == target)
    held = client is None or service_hold.is_held(db, client_id, now=now)
    available = bool(target and not held and os.getenv(FLAGS[channel]) == "1")
    return {"available": available, "enabled": enabled and available, "target": target,
            "consent_version": version}, consent, row, site


def view(db, client_id, channel, now):
    return _state(db, client_id, channel, now)[0]


def set_consent(db, client_id, user_id, channel, enabled, version, target, now):
    state, consent, row, site = _state(db, client_id, channel, now, lock=True)
    role = db.scalar(select(Membership.role).where(Membership.client_id == client_id,
                                                   Membership.user_id == user_id).with_for_update())
    if role != "owner":
        raise ConsentError("owner_only")
    if not state["target"]:
        raise ConsentError("not_connected")
    if target != state["target"]:
        raise ConsentError("target_changed")
    if version != state["consent_version"]:
        raise ConsentError("consent_version_changed")
    if enabled and not state["available"]:
        raise ConsentError("auto_unavailable")
    if enabled:
        if not state["enabled"]:
            if consent is None:
                consent = SocialAutopost(client_id=client_id, channel=channel)
                db.add(consent)
            consent.connection_id, consent.connection_updated_at = row.id, row.updated_at
            consent.site_id, consent.site_url = site.id, site.url
            consent.target, consent.enabled_since = target, now
    elif consent is not None:
        db.delete(consent)
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client",
                    action=channel + ".autopost", detail={"enabled": enabled}))
    db.flush()
    result = view(db, client_id, channel, now)
    db.commit()
    return result


def permitted_target(db, client_id, channel, created_at, now):
    """Цель адаптера только для статьи, созданной после согласия."""
    if channel not in PROVIDERS or os.getenv(FLAGS[channel]) != "1":
        return None
    state, consent, _, _ = _state(db, client_id, channel, now)
    if not state["enabled"] or not created_at or created_at <= consent.enabled_since:
        return None
    return state["target"]


def candidate_filter(channel, now):
    """Предварительный отбор. Перед отправкой повторить permitted_target для статьи и варианта."""
    if channel not in PROVIDERS or os.getenv(FLAGS[channel]) != "1":
        from sqlalchemy import false
        return false()
    valid = (select(SocialAutopost.client_id)
             .join(Connection, Connection.id == SocialAutopost.connection_id)
             .join(Site, Site.id == SocialAutopost.site_id)
             .where(SocialAutopost.client_id == Article.client_id, SocialAutopost.channel == channel,
                    Connection.client_id == Article.client_id, Connection.provider == PROVIDERS[channel],
                    Connection.status == "active", Connection.expires_at > now,
                    Connection.updated_at == SocialAutopost.connection_updated_at,
                    Site.client_id == Article.client_id, Site.url == SocialAutopost.site_url,
                    SocialAutopost.enabled_since < Article.created_at)
             .correlate(Article).exists())
    return and_(Publication.channel == channel, valid)
