import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit
from xml.etree import ElementTree

import pytest

import app
from conftest import needs_db
from logic import card_pages
from logic.card_pages import card_slug, forget_cards
from logic.uniqueness import _unique_top

ID_PREFIX = "00000000-0000-4000-8000-000000000"
SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"

#(id ending, name, rank, uniqueness, concept_uniqueness)
EXTRA_CARDS = [
    ("901", "Outlier", 30000, None, None),
    ("902", "Outlier Beyond", 2000, None, None),
    ("903", "Border Exile", 2001, 0.1, None),
    ("904", "Rankless Wonder", None, None, None),
    ("905", "Singular Oddity", 30000, 0.99, 0.99),
    ("906", "Jötun's Test // Æther Test", 30001, None, None),
]

OFFERED = ["fixture-anchor", "outlier-beyond", "singular-oddity"]
NOT_OFFERED = ["outlier", "border-exile", "rankless-wonder"]


@pytest.fixture(scope="module")
def cards(seeded):
    import db

    def forget():
        forget_cards()
        _unique_top.update(at=0.0, rows=[])

    with db.pool.connection() as conn:
        for ending, name, rank, uniqueness, concept in EXTRA_CARDS:
            conn.execute("""
                INSERT INTO cards (oracle_id, name, mana_cost, type_line, oracle_text, image,
                                   scryfall_uri, text_hash, color_identity, price_usd, price_eur,
                                   cmc, game_changer, legal_commander, layout, image_back,
                                   edhrec_rank, released_at, salt, uniqueness, concept_uniqueness,
                                   unique_line)
                VALUES (%s, %s, '{1}{U}', 'Creature — Test', 'Filler text.', '', '', %s, 'U',
                        '1.00', '1.00', 2, false, true, 'normal', '', %s, '2020-01-01', 0.1,
                        %s, %s, 'Filler text.')
            """, (ID_PREFIX + ending, name, name, rank, uniqueness, concept))
        conn.commit()
    forget()
    yield
    with db.pool.connection() as conn:
        conn.execute("DELETE FROM cards WHERE oracle_id::text = ANY(%s)",
                     ([ID_PREFIX + c[0] for c in EXTRA_CARDS],))
        conn.commit()
    forget()


class Tags(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.found = []
        self.feed(response.get_data(as_text=True))

    def handle_starttag(self, tag, attrs):
        self.found.append((tag, dict(attrs)))

    def canonicals(self):
        return [a["href"] for tag, a in self.found
                if tag == "link" and a.get("rel") == "canonical"]

    def noindex(self):
        return any("noindex" in (a.get("content") or "") for tag, a in self.found
                   if tag == "meta" and a.get("name") == "robots")

    def linked_paths(self):
        return [urlsplit(a.get("href") or "").path for tag, a in self.found if tag == "a"]


def get(url):
    return app.app.test_client().get(url)


def search(name, *others):
    return get("/search?" + urlencode([("q", name), *others]))


def locs(url):
    r = get(url)
    assert r.status_code == 200, url
    root = ElementTree.fromstring(r.get_data())
    return root.tag.split("}")[-1], [e.text.strip() for e in root.iter()
                                     if e.tag.split("}")[-1] == "loc"]


def sitemap_addresses():
    kind, parts = locs("/sitemap.xml")
    assert kind == "sitemapindex"
    found = []
    for part in parts:
        found += locs(urlsplit(part)._replace(scheme="", netloc="").geturl())[1]
    return found


class TestTheSlug:
    @pytest.mark.parametrize("name, slug", [
        ("Path to Exile", "path-to-exile"),
        ("Geomancer's Gambit", "geomancers-gambit"),
        ("Geomancer\u2019s Gambit", "geomancers-gambit"),
        ("Æther Vial", "aether-vial"),
        ("Lim-Dûl's Vault", "lim-duls-vault"),
        ("Lim-Du\u0302l's Vault", "lim-duls-vault"),
        ("Delver of Secrets // Insectile Aberration", "delver-of-secrets-insectile-aberration"),
        ("Who // What // When // Where // Why", "who-what-when-where-why"),
        ("Ach! Hans, Run!", "ach-hans-run"),
        ('Kongming, "Sleeping Dragon"', "kongming-sleeping-dragon"),
        ("+2 Mace", "2-mace"),
        ("1996 World Champion", "1996-world-champion"),
        ("+1 // 007!", "1-007"),
    ])
    def test_it_is_the_readable_form_of_the_name(self, name, slug):
        assert card_slug(name) == slug

    @pytest.mark.parametrize("name", [
        "B.F.M. (Big Furry Monster)",
        "R&D's Secret Lair",
        "Borrowing 100,000 Arrows",
        "Ratonhnhaké\ua789ton",
        "Half ½ Mace²",
    ])
    def test_unusual_characters_never_reach_the_address(self, name):
        assert re.fullmatch(SLUG, card_slug(name))


class Rows:
    def __init__(self, names):
        self.names = names

    def connection(self):
        if self.names is None:
            raise RuntimeError("the database is down")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql):
        return self

    def fetchall(self):
        return [{"name": n, "edhrec_rank": None, "text_changed_at": None} for n in self.names]


@pytest.fixture
def stored(monkeypatch):
    forget_cards()
    yield lambda names: monkeypatch.setattr(card_pages, "pool", Rows(names))
    forget_cards()


class TestTwoNamesThatReadTheSame:
    def test_each_keeps_an_address_of_its_own(self, stored):
        names = ["Glimpse, the Unthinkable", "Glimpse the Unthinkable"]
        stored(names)
        paths = [card_pages.card_path(n) for n in names]
        assert len(set(paths)) == 2
        assert [card_pages.name_at(p.split("/")[-1]) for p in paths] == names


class TestADatabaseThatIsDown:
    def test_a_card_is_an_error_and_not_gone(self, stored):
        stored(None)
        with pytest.raises(ConnectionError):
            card_pages.name_at("sol-ring")

    def test_a_link_can_still_be_written(self, stored):
        stored(None)
        assert card_pages.card_path("Sol Ring") == "/cards/sol-ring"


class TestAnAddressThatIsNoCard:
    def test_it_is_not_found(self):
        assert get("/cards/zzqqxx").status_code == 404


@needs_db
@pytest.mark.usefixtures("cards")
class TestTheCardPage:
    @pytest.mark.parametrize("query", ["", "?colors=U", "?colors=R", "?cur=gbp",
                                       "?colors=U&cur=gbp"])
    def test_the_canonical_is_the_bare_address(self, query):
        r = get("/cards/fixture-anchor" + query)
        assert r.status_code == 200
        canonicals = Tags(r).canonicals()
        assert len(canonicals) == 1
        address = urlsplit(canonicals[0])
        assert address.scheme and address.netloc
        assert (address.path, address.query) == ("/cards/fixture-anchor", "")

    def test_a_name_with_accents_and_two_faces_has_its_page(self):
        r = get("/cards/jotuns-test-aether-test")
        assert r.status_code == 200
        assert urlsplit(Tags(r).canonicals()[0]).path == "/cards/jotuns-test-aether-test"

    def test_capitals_lead_to_the_lowercase_address(self):
        r = get("/cards/Fixture-Anchor")
        assert r.status_code == 301
        assert urlsplit(r.location).path == "/cards/fixture-anchor"

    @pytest.mark.parametrize("slug", ["fixture-anch", "fixture-anchom"])
    def test_an_almost_right_address_is_not_found(self, slug):
        assert get("/cards/" + slug).status_code == 404


@needs_db
@pytest.mark.usefixtures("cards")
class TestOldSearchLinks:
    @pytest.mark.parametrize("name, slug", [
        ("Fixture Anchor", "fixture-anchor"),
        ("fIXTURE aNCHOR", "fixture-anchor"),
        ("Jötun's Test // Æther Test", "jotuns-test-aether-test"),
    ])
    def test_an_exact_name_moves_for_good(self, name, slug):
        r = search(name)
        assert r.status_code == 301
        address = urlsplit(r.location)
        assert (address.path, address.query) == ("/cards/" + slug, "")

    def test_an_exact_name_wins_over_a_more_played_card_containing_it(self):
        r = search("Outlier")
        assert r.status_code == 301
        assert urlsplit(r.location).path == "/cards/outlier"

    def test_every_other_parameter_is_carried_across(self):
        r = search("Fixture Anchor", ("colors", "W"), ("colors", "U"), ("cur", "gbp"),
                   ("note", "a&b=c d"))
        assert r.status_code == 301
        address = urlsplit(r.location)
        assert address.path == "/cards/fixture-anchor"
        assert parse_qs(address.query) == {"colors": ["W", "U"], "cur": ["gbp"],
                                           "note": ["a&b=c d"]}

    def test_a_name_typed_without_its_punctuation_is_found(self):
        r = search("jotuns test aether test")
        assert r.status_code == 302
        assert urlsplit(r.location).path == "/cards/jotuns-test-aether-test"

    @pytest.mark.parametrize("part", ["Fixture Anch", "fixture anch", "anchor"])
    def test_part_of_a_name_moves_only_for_now(self, part):
        r = search(part)
        assert r.status_code == 302
        assert urlsplit(r.location).path == "/cards/fixture-anchor"


@needs_db
@pytest.mark.usefixtures("cards")
class TestANameThatIsOnlySimilar:
    def test_the_near_card_is_suggested_and_not_shown(self):
        r = search("Fixture Anchom")
        assert r.status_code == 404
        assert "Fixture Anchom" in r.get_data(as_text=True)
        tags = Tags(r)
        assert tags.noindex()
        assert "/cards/fixture-anchor" in tags.linked_paths()

    @pytest.mark.parametrize("name", ["Fixture Anch_r", "Fixture%nchor", "%"])
    def test_a_wildcard_does_not_count_as_part_of_a_name(self, name):
        assert search(name).status_code == 404


@needs_db
@pytest.mark.usefixtures("cards")
class TestWhatGoogleIsOffered:
    @pytest.mark.parametrize("slug", OFFERED)
    def test_an_offered_card_is_listed_and_indexable(self, slug):
        r = get("/cards/" + slug)
        assert r.status_code == 200
        assert not Tags(r).noindex()
        assert "/cards/" + slug in [urlsplit(a).path for a in sitemap_addresses()]

    @pytest.mark.parametrize("slug", NOT_OFFERED)
    def test_any_other_card_is_unlisted_and_noindex_but_still_opens(self, slug):
        r = get("/cards/" + slug)
        assert r.status_code == 200
        assert Tags(r).noindex()
        assert "/cards/" + slug not in [urlsplit(a).path for a in sitemap_addresses()]

    def test_no_card_is_listed_twice(self):
        listed = [a for a in sitemap_addresses() if "/cards/" in a]
        assert listed
        assert len(listed) == len(set(listed))

    def test_cards_are_listed_only_by_their_own_address(self):
        for address in map(urlsplit, sitemap_addresses()):
            assert not (address.path == "/search" and "q" in parse_qs(address.query))
            if address.path.startswith("/cards/"):
                assert re.fullmatch("/cards/" + SLUG, address.path)
                assert not address.query

    def test_the_sitemap_and_the_page_agree_on_the_address(self):
        canonical = Tags(get("/cards/fixture-anchor")).canonicals()[0]
        assert canonical in sitemap_addresses()
