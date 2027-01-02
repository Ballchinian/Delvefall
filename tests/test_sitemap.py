from views.crawlers import urlset


class TestTheLastmod:
    def test_a_dated_url_carries_its_lastmod(self):
        out = "".join(urlset([("https://delvefall.com/cards/bolt", "2026-08-15")]))
        assert "<lastmod>2026-08-15</lastmod>" in out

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
