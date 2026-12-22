import re

import pytest

import app


def menu(page, **kwargs):
    with app.app.test_request_context("/"):
        out = app.app.jinja_env.get_template(page).render(types=[], top=[], **kwargs)
    return re.search(r'<details class="adv-filters">.*?</details>', out, flags=re.S).group(0)


@pytest.mark.parametrize("page", ["partials/filters.html", "unique.html"])
def test_the_menu_holds_a_button_that_sends_it(page):
    assert re.search(r'<button type="submit"[^>]*>\s*Apply', menu(page))


def test_the_dealer_says_a_card_comes_with_it():
    assert "Apply and deal a card" in menu("unique.html")
