"""The PR pages owed to sessions with no tab (collins.prowed)."""

from collins.prowed import SESSIONS_MAX, URLS_MAX, OwedPrPages

A, B, C = (f"https://github.com/o/r/pull/{n}" for n in (1, 2, 3))


def test_a_sessions_pages_come_back_once_in_the_order_they_joined():
    owed = OwedPrPages()
    owed.note("s1", B)
    owed.note("s2", C)
    owed.note("s1", A)
    assert owed.take("s1", [A, B, C]) == [B, A]
    assert owed.take("s1", [A, B, C]) == []  # opened: owed no more
    assert owed.take("s2", [C]) == [C]
    assert owed.take("nobody", [A]) == []


def test_a_pr_that_left_the_saved_list_is_not_opened():
    owed = OwedPrPages()
    owed.note("s1", A)
    owed.note("s1", B)
    assert owed.take("s1", [B]) == [B]
    assert owed.take("s1", [A, B]) == []  # nor kept for later


def test_a_url_noted_again_is_one_page():
    owed = OwedPrPages()
    for url in (A, B, A):
        owed.note("s1", url)
    assert owed.take("s1", [A, B]) == [B, A]


def test_the_newest_are_kept_within_the_bounds():
    owed = OwedPrPages()
    urls = [f"https://github.com/o/r/pull/{n}" for n in range(URLS_MAX + 5)]
    for url in urls:
        owed.note("busy", url)
    for n in range(SESSIONS_MAX - 1):
        owed.note(f"s{n}", A)
    assert owed.take("busy", urls) == urls[5:]
    owed.note("busy", A)
    owed.note("s0", B)  # noted again: no longer the oldest
    owed.note("one more", A)
    assert owed.take("s1", [A]) == [] and owed.take("s0", [A, B]) == [A, B]


def test_clear_forgets_everything():
    owed = OwedPrPages()
    owed.note("s1", A)
    owed.clear()
    assert owed.take("s1", [A]) == []
