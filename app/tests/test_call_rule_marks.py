"""Отметка in_rule всегда на той подписи, которую ставит правило сети: случайные действия двух проектов."""
import random
from datetime import timedelta

import pytest
from test_publisher import T0, make_client

from echo_api.publishing import post_calls as calls


def _step(db, r, client, channel, n, model):
    have, key, at = calls.templates(db, client, channel), (client, channel), T0 + timedelta(seconds=n)
    what = r.random()
    if what < .55:
        old = r.choice(have) if have and r.random() < .6 else None
        text, every, was = r.choice(["А", "Б", f"В{n}"]), r.choice([0, 1, 3, 5]), model.get(key)
        try:
            row = calls.save_template(db, client, channel, old and str(old.id), old.name if old else f"И{n}", text,
                                      every, user_id=None, now=at)
        except calls.CallError as e:
            assert e.code == "template_limit"
            return
        if every:
            model[key] = (text, every, str(row.id))
        elif was and (was[2] == str(row.id) or was[2] is None and was[0] == text):
            model.pop(key)
    elif what < .7 and have:
        gone = str(r.choice(have).id)
        assert calls.delete_template(db, client, channel, gone)
        if model.get(key) and model[key][2] == gone:
            model.pop(key)
    elif what < .85:
        calls.put(db, client, None, channel, "А", user_id=None, now=at)
        model[key] = ("А", 1, None)
    else:
        calls.drop(db, client, None, channel)
        model.pop(key, None)


@pytest.mark.parametrize("seed", range(4))
def test_mark_follows_the_rule_of_its_project_and_network(db, seed):
    r = random.Random(seed)
    clients = [make_client(db, f"q{i}", site=f"https://q{i}.ru") for i in range(2)]
    db.commit()
    model: dict = {}
    for n in range(60):
        _step(db, r, r.choice(clients), r.choice(("tg", "vk")), n, model)
        db.commit()
        for client in clients:
            for channel in ("tg", "vk"):
                rule, want = calls.rule(db, client, channel), model.get((client, channel))
                marks = [str(t.id) for t in calls.templates(db, client, channel) if t.in_rule]
                assert ((rule.text, rule.every) if rule else None) == (want[:2] if want else None), n
                assert marks == ([want[2]] if want and want[2] else []), n
