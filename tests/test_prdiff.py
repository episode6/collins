"""prdiff: a PR's changed files as the native diff view's model."""

from collins import diffmodel, prdetail, prdiff

STANZA = (
    "diff --git a/collins/a.py b/collins/a.py\n"
    "index 1111111..2222222 100644\n"
    "--- a/collins/a.py\n"
    "+++ b/collins/a.py\n"
    "@@ -1,2 +1,2 @@\n"
    "-old\n"
    "+new\n"
    " context\n"
)
HUNKS = "@@ -1,2 +1,2 @@\n-old\n+new\n context\n"


def _file(path="collins/a.py", patch=STANZA, additions=1, deletions=1, change_type=""):
    return prdetail.PrFile(
        path=path, additions=additions, deletions=deletions, patch=patch, change_type=change_type
    )


def test_a_whole_stanza_parses_to_its_hunks():
    (file,) = prdiff.diff_files([_file()])
    assert file.path == "collins/a.py"
    assert file.kind == diffmodel.KIND_CHANGE
    assert len(file.hunks) == 1
    assert [line.kind for line in file.hunks[0].lines] == [
        diffmodel.DEL,
        diffmodel.ADD,
        diffmodel.CONTEXT,
    ]
    assert (file.additions, file.deletions) == (1, 1)


def test_bare_hunks_get_a_header_for_their_path():
    file = prdiff.diff_file(_file(patch=HUNKS))
    assert file.path == "collins/a.py"
    assert len(file.hunks) == 1
    assert file.hunks[0].new_start == 1


def test_bare_hunks_of_an_added_file_read_as_new():
    file = prdiff.diff_file(_file(path="n.txt", patch="@@ -0,0 +1 @@\n+hi\n", change_type="ADDED"))
    assert file.path == "n.txt"
    assert len(file.hunks) == 1


def test_no_patch_is_a_placeholder_with_ghs_counts():
    file = prdiff.diff_file(_file(patch=None, additions=7, deletions=3))
    assert file.kind == diffmodel.KIND_TOO_LARGE
    assert file.hunks == ()
    assert (file.additions, file.deletions) == (7, 3)


def test_a_stanza_that_parses_to_nothing_is_a_placeholder():
    file = prdiff.diff_file(_file(patch="diff --git \n"))
    assert file.kind == diffmodel.KIND_TOO_LARGE
    assert file.path == "collins/a.py"


def test_a_binary_stanza_is_binary():
    stanza = (
        "diff --git a/i.png b/i.png\n"
        "index 1111111..2222222 100644\n"
        "Binary files a/i.png and b/i.png differ\n"
    )
    file = prdiff.diff_file(_file(path="i.png", patch=stanza))
    assert file.kind == diffmodel.KIND_BINARY
    assert file.path == "i.png"


def test_the_prs_path_wins_and_duplicates_keep_the_first():
    files = prdiff.diff_files([_file(), _file(patch=HUNKS), _file(path="b.py", patch=None)])
    assert [f.path for f in files] == ["collins/a.py", "b.py"]
    assert files[0].patch == STANZA


def test_stable_keys_hold_across_two_reads_of_one_reply():
    one = prdiff.diff_file(_file())
    two = prdiff.diff_file(_file())
    assert diffmodel.stable_keys(one) == diffmodel.stable_keys(two)
