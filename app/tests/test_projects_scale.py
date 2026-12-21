"""Синтетические проекты проверяются через штатный HTTP-клиент и тестовую базу."""
import uuid

import pytest
from helpers import sign_in
from sqlalchemy import select

from echo_api import projects
from echo_api.models import Client, Membership, Site


@pytest.mark.parametrize("size", [10, 100, 500])
def test_project_pages_at_scale_and_isolation(web, db, size):
    sign_in(web)
    current = web.get("/api/projects").json()["current"]
    user_id = db.scalar(select(Membership.user_id).where(Membership.client_id == uuid.UUID(current)))
    assert user_id is not None
    token = uuid.uuid4().hex[:12]
    clients = [
        Client(id=uuid.uuid4(), name=f"Проверка {token} {i:04d}", slug=f"s-{token}-{i}")
        for i in range(size)
    ]
    foreign = Client(id=uuid.uuid4(), name=f"Проверка {token} чужой", slug=f"f-{token}")
    db.add_all([*clients, foreign])
    db.flush()
    # Роль участника также дает право чтения, но не занимает лимит владельца.
    db.add_all([Membership(user_id=user_id, client_id=c.id, role="member") for c in clients])
    db.add_all([Site(client_id=c.id, url=f"https://s-{token}-{i}.example.com", engine="unknown")
                for i, c in enumerate(clients)])
    db.add(Site(client_id=foreign.id, url=f"https://foreign-{token}.example.com", engine="unknown"))
    db.commit()

    seen = []
    offset = 0
    while True:
        response = web.get("/api/projects", params={"q": token, "limit": 50, "offset": offset})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        page = response.json()
        assert page["total"] == size and page["current"] == current
        assert len(page["projects"]) <= 50
        assert all(p["role"] == "member" and not p["current"] for p in page["projects"])
        seen.extend(p["id"] for p in page["projects"])
        if page["next_offset"] is None:
            break
        assert page["next_offset"] > offset
        offset = page["next_offset"]
    assert len(seen) == len(set(seen)) == size
    assert set(seen) == {str(c.id) for c in clients}
    assert str(foreign.id) not in seen

    # Поиск по адресу также ограничен членствами, включая чужой адрес с тем же маркером.
    found = web.get("/api/projects", params={"q": f"s-{token}-0.example.com"}).json()
    assert [p["id"] for p in found["projects"]] == [str(clients[0].id)]
    hidden = web.get("/api/projects", params={"q": f"foreign-{token}"}).json()
    assert hidden["total"] == 0 and hidden["projects"] == []
    for target in (foreign.id, uuid.uuid4()):
        denied = web.get("/api/projects", params={"limit": 1}, headers={projects.HEADER: str(target)})
        assert denied.status_code == 404 and denied.json() == {"error": "project_not_found"}
    allowed = web.get("/api/projects", params={"limit": 1}, headers={projects.HEADER: str(clients[-1].id)})
    assert allowed.status_code == 200 and allowed.json()["current"] == str(clients[-1].id)
