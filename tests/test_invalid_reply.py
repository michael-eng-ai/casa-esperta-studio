"""A model that answers without valid JSON must cost one retry, not the whole queue: the bad reply is
never cached and the video stays where it was so the next run tries again."""

import pytest

from casa_studio import db
from casa_studio.gateway import Gateway
from casa_studio.mock_llm import mock_responder
from casa_studio.pipeline import AWAIT_FRAMES, PLANNED, InvalidReply, Studio, parse_json

NOT_JSON = "Claro! Aqui esta o roteiro que voce pediu."


def studio_with(settings, con, responder, channels=("maos_macro",)) -> Studio:
    for name, channel in settings.channels.items():
        channel["enabled"] = name in channels
        for shot in channel["shots"]:
            shot["seconds"] = 1
    return Studio(settings, con, Gateway(settings, con, responder=responder))


@pytest.mark.parametrize("reply", [NOT_JSON, '{"hook": "sem fechar', "[1, 2, 3]", '{"a": 1} e {"b": 2}'])
def test_parse_json_rejects_anything_that_is_not_one_json_object(reply):
    with pytest.raises(InvalidReply):
        parse_json(reply)


def test_one_malformed_reply_is_retried_within_the_same_run(settings, con):
    writer_calls = []

    def flaky_writer(agent, system, user):
        if agent == "lina":
            writer_calls.append(user)
            if len(writer_calls) == 1:
                return NOT_JSON
        return mock_responder(agent, system, user)

    studio = studio_with(settings, con, flaky_writer)
    studio.plan(1)

    studio.produce()

    assert db.one(con, "SELECT status FROM videos") == AWAIT_FRAMES
    assert len(writer_calls) == 3  # bad draft, retried draft, final


def test_model_that_keeps_answering_garbage_skips_the_video_and_spares_the_others(settings, con):
    def broken_for_one_channel(agent, system, user):
        if agent == "lina" and "CANAL: maos_macro" in user:
            return NOT_JSON
        return mock_responder(agent, system, user)

    studio = studio_with(settings, con, broken_for_one_channel, channels=("maos_macro", "curiosidade"))
    studio.plan(1)

    touched = studio.produce()

    statuses = {r["channel"]: r["status"] for r in db.rows(con, "SELECT channel, status FROM videos")}
    assert statuses == {"maos_macro": PLANNED, "curiosidade": AWAIT_FRAMES}
    assert touched == ["v001-curiosidade"]
    assert any("v001-maos_macro" in line and "JSON" in line for line in studio.log)


def test_malformed_reply_is_not_cached_so_the_next_run_asks_the_model_again(settings, con):
    healthy = {"now": False}
    writer_calls = []

    def writer(agent, system, user):
        if agent == "lina":
            writer_calls.append(user)
            if not healthy["now"]:
                return NOT_JSON
        return mock_responder(agent, system, user)

    studio = studio_with(settings, con, writer)
    studio.plan(1)
    studio.produce()
    assert db.one(con, "SELECT status FROM videos") == PLANNED
    calls_while_broken = len(writer_calls)

    healthy["now"] = True
    studio.produce()

    assert db.one(con, "SELECT status FROM videos") == AWAIT_FRAMES
    assert len(writer_calls) > calls_while_broken
    assert db.one(con, "SELECT COUNT(*) FROM llm_cache WHERE response=?", (NOT_JSON,)) == 0


def test_poisoned_cache_entry_from_an_older_version_is_discarded(settings, con):
    studio = studio_with(settings, con, mock_responder)
    studio.plan(1)
    studio.produce()
    con.execute("UPDATE videos SET status=?", (PLANNED,))
    con.execute("UPDATE llm_cache SET response=?", (NOT_JSON,))
    con.commit()

    studio.produce()

    assert db.one(con, "SELECT status FROM videos") == AWAIT_FRAMES
    assert db.one(con, "SELECT COUNT(*) FROM llm_cache WHERE response=?", (NOT_JSON,)) == 0
