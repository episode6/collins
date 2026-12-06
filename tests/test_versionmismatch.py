"""The service-and-window version comparison behind the orange banner."""

from collins.versionmismatch import (
    BUILD_DIFFERENT,
    DIFFERENT,
    SERVICE_OLDER,
    WINDOW_OLDER,
    banner_words,
    compare,
)

A = "a" * 40
B = "b" * 40


def test_the_same_version_or_none_says_nothing():
    assert compare("0.2.3", "0.2.3") is None
    assert compare(None, "0.2.3") is None
    assert compare("", "0.2.3") is None


def test_an_older_service_is_told_apart_from_an_older_window():
    assert compare("0.2.2", "0.2.3") == SERVICE_OLDER
    assert compare("0.3.0", "0.2.9") == WINDOW_OLDER
    assert compare("0.2.10", "0.2.9") == WINDOW_OLDER


def test_a_snapshot_comes_before_its_release():
    assert compare("0.2.3.dev0", "0.2.3") == SERVICE_OLDER
    assert compare("0.2.3", "0.2.3.dev0") == WINDOW_OLDER
    assert compare("0.2.2", "0.2.3.dev0") == SERVICE_OLDER


def test_an_unordered_difference_is_still_a_mismatch():
    assert compare("0.2.3+local", "0.2.3") == DIFFERENT
    assert compare("0.2", "0.2.0") == DIFFERENT
    assert compare("something", "0.2.3") == DIFFERENT
    assert compare("v0.2.2", "0.2.3") == DIFFERENT  # not a form __version__ takes
    assert compare("0.2.3-dev0", "0.2.3") == DIFFERENT


def test_the_words_name_both_versions():
    for verdict in (SERVICE_OLDER, WINDOW_OLDER, DIFFERENT):
        words = banner_words(verdict, "0.2.2", "0.2.3")
        assert "0.2.2" in words and "0.2.3" in words
    assert "Restart" in banner_words(SERVICE_OLDER, "0.2.2", "0.2.3")
    assert "reopen" in banner_words(WINDOW_OLDER, "0.2.4", "0.2.3")


def test_a_remote_service_is_only_named():
    for verdict in (SERVICE_OLDER, WINDOW_OLDER, DIFFERENT):
        words = banner_words(verdict, "0.2.2", "0.2.3", remote="box")
        assert "box" in words and "0.2.2" in words and "0.2.3" in words
        assert "Restart" not in words and "reopen" not in words


def test_two_builds_of_one_version_differ():
    assert compare("0.2.3", "0.2.3", A, B) == BUILD_DIFFERENT
    assert compare("0.2.3", "0.2.3", A, A + ".dirty") == BUILD_DIFFERENT
    assert compare("0.2.3", "0.2.3", A, A) is None


def test_builds_are_compared_only_when_both_sides_have_one():
    assert compare("0.2.3", "0.2.3", A, None) is None
    assert compare("0.2.3", "0.2.3", None, B) is None
    assert compare("0.2.3", "0.2.3", "", B) is None


def test_a_version_difference_outranks_the_builds():
    assert compare("0.2.2", "0.2.3", A, B) == SERVICE_OLDER


def test_the_build_words_name_short_builds():
    words = banner_words(BUILD_DIFFERENT, "0.2.3", "0.2.3", service_build=A, window_build=B + ".dirty")
    assert "aaaaaaaaa" in words and "bbbbbbbbb.dirty" in words and A not in words
    assert "Restart" in words and "reopen" in words
    remote = banner_words(BUILD_DIFFERENT, "0.2.3", "0.2.3", remote="box", service_build=A, window_build=B)
    assert "box" in remote and "aaaaaaaaa" in remote and "Restart" not in remote
