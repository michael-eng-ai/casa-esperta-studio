"""Garimpo can suggest a title that is already in the queue. The duplicate must be skipped: turning it
into a video would point at a topic that does not exist and break every later run."""

import json

from casa_studio import db
from casa_studio.gateway import Gateway
from casa_studio.mock_llm import mock_responder
from casa_studio.pipeline import Studio


def studio_suggesting(settings, con, titles: list[str]) -> Studio:
    for name, channel in settings.channels.items():
        channel["enabled"] = name == "maos_macro"
        for shot in channel["shots"]:
            shot["seconds"] = 1

    def responder(agent, system, user):
        if agent == "garimpo":
            return json.dumps({"topics": [{"title": t, "pillar": "limpeza"} for t in titles]}, ensure_ascii=False)
        return mock_responder(agent, system, user)

    return Studio(settings, con, Gateway(settings, con, responder=responder))


def test_duplicate_title_from_garimpo_creates_no_video(settings, con):
    titles: list[str] = []
    studio = studio_suggesting(settings, con, titles)
    studio.plan(2)
    studio.produce()  # fills the ledger, so the connection's last rowid is far from any topic id
    titles.append(db.one(con, "SELECT title FROM topics WHERE id=1"))

    planned = studio.plan(1, new=True)

    assert planned == []
    assert db.one(con, "SELECT COUNT(*) FROM videos") == 2
    orphans = db.one(con, "SELECT COUNT(*) FROM videos v LEFT JOIN topics t ON t.id=v.topic_id WHERE t.id IS NULL")
    assert orphans == 0
    studio.produce()  # must not raise


def test_new_title_next_to_a_duplicate_is_still_planned(settings, con):
    titles: list[str] = []
    studio = studio_suggesting(settings, con, titles)
    studio.plan(1)
    studio.produce()
    titles += [db.one(con, "SELECT title FROM topics WHERE id=1"), "Por que a borracha da geladeira mofa"]

    planned = studio.plan(2, new=True)

    new_id = db.one(con, "SELECT id FROM topics WHERE title=?", ("Por que a borracha da geladeira mofa",))
    assert planned == [f"v{new_id:03d}-maos_macro"]
    assert any("ja estava na fila" in line for line in studio.log)
