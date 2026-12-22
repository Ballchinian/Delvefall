from views.crawlers import CARD_TIERS, CARD_TIER_BY_KEY, SITEMAP_KEYS, urlset


class TestTheBands:
    def test_the_bands_are_contiguous(self):
        #a gap is a card in no sitemap
        for earlier, later in zip(CARD_TIERS, CARD_TIERS[1:]):
            assert earlier["hi"] is not None, "only the last band may be open ended"
            assert later["lo"] == earlier["hi"] + 1

    def test_the_bands_start_at_the_top_and_never_overlap(self):
        assert CARD_TIERS[0]["lo"] == 1
        for tier in CARD_TIERS:
            assert tier["hi"] is None or tier["lo"] <= tier["hi"]

    def test_the_last_band_is_open_ended(self):
        assert CARD_TIERS[-1]["hi"] is None

    def test_every_key_is_distinct(self):
        keys = [t["key"] for t in CARD_TIERS]
        assert len(keys) == len(set(keys))
        assert set(CARD_TIER_BY_KEY) == set(keys)


class TestTheIndex:
    def test_the_index_names_the_pages_part_and_every_band(self):
        assert SITEMAP_KEYS == ["pages"] + [t["key"] for t in CARD_TIERS]

    def test_no_key_collides_with_the_pages_part(self):
        #answered before the bands, so a band with this name is unreachable
        assert "pages" not in CARD_TIER_BY_KEY


class TestTheLastmod:
    def test_a_dated_url_carries_its_lastmod(self):
        out = "".join(urlset([("https://delvefall.com/search?q=Bolt", "2026-08-15")]))
        assert "<lastmod>2026-08-15</lastmod>" in out

    def test_an_undated_url_carries_nothing(self):
        out = "".join(urlset([("https://delvefall.com/guide", None)]))
        assert "lastmod" not in out
        assert "<url><loc>https://delvefall.com/guide</loc></url>" in out

    def test_one_missing_date_does_not_borrow_its_neighbour(self):
        out = "".join(urlset([("https://delvefall.com/a", "2026-08-15"),
                              ("https://delvefall.com/b", None)]))
        assert out.count("<lastmod>") == 1
        assert "<url><loc>https://delvefall.com/b</loc></url>" in out


class TestLlmsTxtMakesNoClaimFromABlip:
    def test_no_count_is_printed_when_there_is_none(self, monkeypatch):
        import app
        import views.crawlers
        monkeypatch.setattr(views.crawlers, "precon_total", lambda: 0)
        monkeypatch.setattr(views.crawlers, "card_total", lambda: 0)
        body = app.app.test_client().get("/llms.txt").get_data(as_text=True)
        assert "all 0" not in body
        assert " 0 of them" not in body
        assert "every official" in body
