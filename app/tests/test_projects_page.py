"""Поиск и страницы проектов сохраняют границы членства."""
import uuid

from helpers import ORIGIN, sign_in

from echo_api import projects
from echo_api.models import AppUser, Client, Membership

H = {"Origin": ORIGIN}


def test_owned_limit_configuration():
    for raw, expected in ((None, 10), ("", 10), ("0", 10), ("-1", 10), ("oops", 10),
                          ("100", 100), ("500", 500), ("2147483648", 10)):
        assert projects._owned_limit(raw) == expected


def test_search_pagination_and_legacy_contract(web, db):
    sign_in(web)
    for name in ("Тест 100%", "Тест 100_", "Тест другой"):
        response = web.post("/api/projects", json={"name": name}, headers=H)
        assert response.status_code == 201
    foreign = Client(name="Тест чужой", slug="foreign-page-test")
    db.add(foreign)
    db.commit()
    legacy = web.get("/api/projects").json()
    assert set(legacy) == {"projects", "current", "limit"}
    assert legacy["limit"] == projects.MAX_OWNED
    first = web.get("/api/projects", params={"q": "Тест", "limit": 2}).json()
    second = web.get("/api/projects", params={"q": "Тест", "limit": 2, "offset": first["next_offset"]}).json()
    assert first["total"] == second["total"] == 3
    assert second["next_offset"] is None
    ids = [p["id"] for p in first["projects"] + second["projects"]]
    assert len(set(ids)) == 3 and str(foreign.id) not in ids
    exact = web.get("/api/projects", params={"q": "100%"}).json()
    assert [p["name"] for p in exact["projects"]] == ["Тест 100%"]
    assert web.get("/api/projects", params={"q": "Тест", "limit": 101}).status_code == 422
    assert web.get("/api/projects", params={"offset": -1}).status_code == 422
    for bad in (str(foreign.id), str(uuid.uuid4()), "bad"):
        reply = web.get("/api/projects", params={"limit": 1}, headers={projects.HEADER: bad})
        assert reply.status_code == 404 and reply.json() == {"error": "project_not_found"}


def test_current_project_cookie_falls_back_and_header_wins(web, db):
    sign_in(web)
    original = web.get("/api/projects").json()["current"]
    response = web.post("/api/projects", json={"name": "Второй"}, headers=H)
    second = response.json()["id"]
    page = web.get("/api/projects", params={"limit": 1}, headers={projects.HEADER: original}).json()
    assert page["current"] == original
    web.cookies.set(projects.COOKIE, str(uuid.uuid4()))
    page = web.get("/api/projects", params={"limit": 1}).json()
    assert page["current"] == original and second != original


def test_search_sees_only_own_memberships(web, db):
    """Чужой проект со своим владельцем не виден ни списком, ни поиском: отсекает членство человека, а не join."""
    sign_in(web)
    other = AppUser(email="other-page@example.org", display_name="Другой")
    foreign = Client(name="Секрет другого", slug="other-page-secret")
    db.add_all([other, foreign])
    db.flush()
    db.add(Membership(user_id=other.id, client_id=foreign.id, role="owner"))
    db.commit()
    for params in ({"limit": 100}, {"q": "Секрет"}, {"q": "other-page-secret"}):
        page = web.get("/api/projects", params=params).json()
        assert str(foreign.id) not in [p["id"] for p in page["projects"]]
        assert page["total"] == (1 if params == {"limit": 100} else 0)


def test_nul_in_search_is_removed_not_500(web):
    sign_in(web)
    assert web.post("/api/projects", json={"name": "Альфа"}, headers=H).status_code == 201
    for raw in ("Аль\x00фа", "\x00"):
        reply = web.get("/api/projects", params={"q": raw})
        assert reply.status_code == 200, reply.text
        assert "Альфа" in [p["name"] for p in reply.json()["projects"]]
