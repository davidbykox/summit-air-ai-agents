from pathlib import Path

import pytest

from booking_core.store import Store, Tokens
from scripts.oauth_bootstrap import export_tokens, import_tokens, read_code


def test_the_code_is_read_from_the_callback() -> None:
    assert read_code("/callback?code=abc&state=s1", "s1") == "abc"


@pytest.mark.parametrize(
    "path",
    [
        "/callback?code=abc&state=other",  # not our login
        "/callback?code=abc",
        "/callback?state=s1",
        "/callback?error=access_denied&state=s1",
    ],
)
def test_a_wrong_or_empty_callback_is_refused(path: str) -> None:
    with pytest.raises(ValueError):
        read_code(path, "s1")


def test_tokens_move_to_another_store_and_leave_no_copy(tmp_path: Path) -> None:
    here, there = Store(tmp_path / "here.db"), Store(tmp_path / "there.db")
    tokens = Tokens("access", "refresh", 123)
    here.save_tokens(tokens)
    file = tmp_path / "tokens.json"

    export_tokens(here, file)

    # With rotation on, two holders would kill each other's refresh token.
    assert here.tokens() is None

    import_tokens(there, file)

    assert there.tokens() == tokens
    assert not file.exists()


def test_exporting_without_a_login_writes_nothing(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        export_tokens(Store(tmp_path / "empty.db"), tmp_path / "tokens.json")

    assert not (tmp_path / "tokens.json").exists()


def test_export_never_overwrites_a_file_and_keeps_the_login(tmp_path: Path) -> None:
    here, file = Store(tmp_path / "here.db"), tmp_path / "tokens.json"
    here.save_tokens(Tokens("access", "refresh", 123))
    file.write_text("not yet imported")

    with pytest.raises(FileExistsError):
        export_tokens(here, file)

    assert here.tokens() and file.read_text() == "not yet imported"


def test_import_refuses_tokens_older_than_the_ones_held(tmp_path: Path) -> None:
    here, there = Store(tmp_path / "here.db"), Store(tmp_path / "there.db")
    here.save_tokens(Tokens("old", "old", 100))
    there.save_tokens(Tokens("new", "new", 200))
    export_tokens(here, tmp_path / "tokens.json")

    with pytest.raises(SystemExit):
        import_tokens(there, tmp_path / "tokens.json")

    assert there.tokens() == Tokens("new", "new", 200)
