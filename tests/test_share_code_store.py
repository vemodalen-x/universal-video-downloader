import os

import pytest

import share_code_store
from share_code_store import ShareCodeStore


PIKPAK = "https://mypikpak.com/s/SyntheticShare001"
OTHER_PIKPAK = "https://mypikpak.com/s/SyntheticShare002"
BAIDU = "https://pan.baidu.com/s/1SyntheticShare001"
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Requires Windows user DPAPI")


def test_encrypted_share_code_survives_reopening_without_cross_share_lookup(tmp_path):
    original = ShareCodeStore(tmp_path)
    assert original.remember(PIKPAK + "?s_code=test-code", "LocalFixtureCode42")
    assert original.remember(BAIDU + "?pwd=t3st", "t3st")
    reopened = ShareCodeStore(tmp_path)
    assert reopened.read("https://mypikpak.net/s/SyntheticShare001/item") == "LocalFixtureCode42"
    assert reopened.read(BAIDU + "#list/path=folder") == "t3st"
    assert reopened.read(OTHER_PIKPAK) == ""
    for url in ("https://mypikpak.com/not-share", "https://mypikpak.com.evil.test/s/SyntheticShare001",
                "https://user@mypikpak.com/s/SyntheticShare001", "https://mypikpak.com:1234/s/SyntheticShare001"):
        assert reopened.read(url) == ""
        assert not reopened.remember(url, "LocalFixtureCode42")
    files = list(tmp_path.glob("*.bin"))
    assert len(files) == 2
    for file in files:
        data = file.read_bytes()
        assert b"LocalFixtureCode42" not in data and b"SyntheticShare" not in data
        assert b"https://" not in data and b"t3st" not in data


def test_wrong_code_does_not_remove_different_saved_code(tmp_path):
    store = ShareCodeStore(tmp_path)
    assert store.remember(PIKPAK, "first")
    assert store.forget(PIKPAK, only_if="typo")
    assert store.read(PIKPAK) == "first"
    assert store.forget(PIKPAK, only_if="first")
    assert ShareCodeStore(tmp_path).read(PIKPAK) == ""


def test_copied_or_unreadable_encrypted_blob_is_not_reused(tmp_path):
    store = ShareCodeStore(tmp_path)
    assert store.remember(PIKPAK, "first")
    source = next(tmp_path.glob("*.bin"))
    assert store.remember(OTHER_PIKPAK, "second")
    target = next(p for p in tmp_path.glob("*.bin") if p != source)
    target.write_bytes(source.read_bytes())
    assert store.read(OTHER_PIKPAK) == ""
    source.write_bytes(b"UVDS1not a DPAPI blob")
    assert store.read(PIKPAK) == ""


def test_dpapi_failure_never_replaces_good_data_or_leaves_plaintext(tmp_path, monkeypatch):
    store = ShareCodeStore(tmp_path)
    assert store.remember(PIKPAK, "original")
    def unavailable(_):
        raise OSError("DPAPI unavailable")
    monkeypatch.setattr(share_code_store, "_dpapi_protect", unavailable)
    assert not store.remember(PIKPAK, "replacement")
    assert not store.remember(BAIDU, "t3st")
    assert store.read(PIKPAK) == "original"
    assert len(list(tmp_path.iterdir())) == 1
