import re

import pytest

import app


def outside_links(path):
    out = app.app.test_client().get(path).get_data(as_text=True)
    return re.findall(r'<a [^>]*href="https?://[^>]*>.*?</a>', out, flags=re.S)


@pytest.mark.parametrize("path,count", [("/", 2), ("/guide", 4), ("/privacy", 3), ("/support", 3)])
def test_every_link_off_the_site_shows_it_and_says_it(path, count):
    links = outside_links(path)
    assert len(links) == count
    for link in links:
        assert 'target="_blank"' in link
        assert "opens in a new tab" in re.sub(r"<[^>]+>", "", link)


def test_a_decklist_link_still_names_its_deck():
    macro = app.app.jinja_env.get_template("partials/outside.html").module.outside
    said = re.sub(r"<[^>]+>", "", str(macro("https://x.test", "official decklist", " for Mind Seize")))
    assert said == "official decklist for Mind Seize (opens in a new tab)"
