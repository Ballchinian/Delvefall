import pytest

from nightly import night


def names(night):
    return {name for name, in night.rows("SELECT name FROM cards")}


def prices(night):
    return {float(usd) for usd, in night.rows("SELECT DISTINCT price_usd FROM cards")}


def at_price(cards, usd):
    return [{**c, "prices": {"usd": usd}} for c in cards]


@pytest.fixture
def ten(night):
    from ingest import embed_model, update
    cards = [{"name": "Card %d" % i, "oracle_text": "Draw a card."} for i in range(10)]
    for c in cards:
        c["oracle_id"] = night.card(c["name"])
        #an unchanged card is not embedded, which would need the model
        night.conn.execute("UPDATE cards SET text_hash = %s WHERE oracle_id = %s", (update.card_hash(c), c["oracle_id"]))
    with night.conn.transaction():
        embed_model.record_run(night.conn, "never", False, embed_model.model_release()["sha256"])
    night.serve_cards("day 1", at_price(cards, "1"))
    night.run("update")
    assert prices(night) == {1}
    return cards


@pytest.mark.parametrize("left", [0, 8])
def test_a_short_file_fails_the_step_keeps_the_cards_and_is_tried_again(night, ten, left):
    night.serve_cards("day 2", at_price(ten[:left], "2"))
    with pytest.raises(SystemExit) as stopped:
        night.run("update")
    assert stopped.value.code == 1
    assert names(night) == {c["name"] for c in ten}
    assert prices(night) == {1}
    night.serve_cards("day 2", at_price(ten, "2"))
    night.run("update")
    assert prices(night) == {2}


def test_a_tenth_fewer_is_an_ordinary_night(night, ten):
    night.serve_cards("day 2", ten[:9])
    night.run("update")
    assert names(night) == {c["name"] for c in ten[:9]}


def test_a_real_drop_can_be_accepted_by_hand(night, ten, monkeypatch):
    night.serve_cards("day 2", ten[:5])
    monkeypatch.setattr("sys.argv", ["update", "--accept-smaller"])
    night.run("update")
    assert names(night) == {c["name"] for c in ten[:5]}
