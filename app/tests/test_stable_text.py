"""stable_text убирает только метки времени, uuid и хеши: число клиента в любом другом месте ответа остается видимым."""
import uuid

from helpers import stable_text

UID = "00003331-3331-4331-8331-333133313331"


def test_uuid_timestamps_and_hashes_are_removed():
    body = {"id": UID, "created_at": "2026-12-18T22:04:03.333133+00:00", "due_on": "2026-12-21",
            "sha": "a" * 31 + "3331" + "b" * 29, "n": 5}
    text = stable_text(body)
    assert "3331" not in text and "2026" not in text and '"n": 5' in text
    assert stable_text("id=%s at 2026-12-18 22:04:03.333133" % uuid.UUID(UID)) == "id=~ at ~"


def test_value_in_any_other_place_stays_visible():
    for leak in ({"values": {"impressions": 3331}}, {"3331": 1}, {"note": "всего 3331 показ"},
                 {"items": [{"id": UID, "x": 3331}]}, {"when": "2026-12-18T22:04:03Z", "clicks": 3331},
                 {"label": "3331-3331-4331"}):
        assert "3331" in stable_text(leak), leak
    assert "3331" in stable_text("текст 3331 и uuid " + UID)
