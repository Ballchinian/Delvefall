#unfurls on other sites hold the share picture's address and google holds the
#logo's, so both have to keep answering from the top of static/

import pytest

import app


@pytest.mark.parametrize("name", ["DelvefallShare.png", "DelvefallLogo.png"])
def test_the_address_other_sites_hold_leads_to_the_picture(name):
    client = app.app.test_client()
    moved = client.get("/static/" + name + "?v=1a2b3c4d")
    assert moved.status_code == 301
    got = client.get(moved.headers["Location"])
    assert got.status_code == 200
    assert got.mimetype == "image/png"


def test_a_picture_that_never_existed_is_not_redirected():
    assert app.app.test_client().get("/static/DelvefallNothing.png").status_code == 404
