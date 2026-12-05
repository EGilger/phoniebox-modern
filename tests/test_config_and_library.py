"""Card database, settings and library tests.

These cover the parts that a wrong value could break silently: UID formats
from different readers, the "second swipe restarts but the card resumes"
warning, uploads that try to escape the library, and the parent PIN.
"""

from __future__ import annotations

import io

import pytest

from phoniebox import policy
from phoniebox.cards import CardError, CardStore, normalise_target, normalise_uid
from phoniebox.library import Library, LibraryError, safe_join
from phoniebox.settings import SettingsError, SettingsStore, password_hash, password_matches


# ---------------------------------------------------------------------------
# UIDs
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("a1b2c3d4", "A1B2C3D4"),
        ("A1 B2 C3 D4", "A1B2C3D4"),
        ("a1:b2:c3:d4", "A1B2C3D4"),
        ("04a1b2c3d4e5f6", "04A1B2C3D4E5F6"),   # 7-byte NTAG UID
        ("04-A1-B2-C3-D4-E5-F6", "04A1B2C3D4E5F6"),
        ("1234567890", "1234567890"),
    ],
)
def test_uid_normalisation(raw, expected):
    assert normalise_uid(raw) == expected


@pytest.mark.parametrize("raw", ["", "  ", "zzzzzz", "12", "A" * 40])
def test_bad_uids_are_rejected(raw):
    with pytest.raises(CardError):
        normalise_uid(raw)


def test_target_validation():
    assert normalise_target("folder", "Kids/Peppa") == "Kids/Peppa"
    assert normalise_target("folder", "Kids/") == "Kids"
    with pytest.raises(CardError):
        normalise_target("folder", "../etc")
    with pytest.raises(CardError):
        normalise_target("radio", "not a url")
    assert normalise_target("radio", "http://stream.example.org/live.mp3").startswith("http")


# ---------------------------------------------------------------------------
# Card store
# ---------------------------------------------------------------------------
def test_card_roundtrip_and_yaml_is_human_readable(tmp_path):
    store = CardStore(tmp_path / "cards.yaml")
    store.upsert("a1b2c3d4", {"kind": "folder", "target": "Kids/Peppa", "title": "Peppa",
                              "mode": "hold", "resume": "resume"})
    text = (tmp_path / "cards.yaml").read_text()
    assert "Peppa" in text and "A1B2C3D4" in text
    reopened = CardStore(tmp_path / "cards.yaml")
    record = reopened.get("A1B2C3D4")
    assert record.mode == "hold" and record.target == "Kids/Peppa"


def test_partial_update_keeps_other_fields(tmp_path):
    store = CardStore(tmp_path / "cards.yaml")
    store.upsert("A1B2C3D4", {"kind": "folder", "target": "Music", "title": "Album"})
    store.upsert("A1B2C3D4", {"shuffle": True}, partial=True)
    record = store.get("A1B2C3D4")
    assert record.title == "Album" and record.shuffle is True


def test_delete_card(tmp_path):
    store = CardStore(tmp_path / "cards.yaml")
    store.upsert("A1B2C3D4", {"kind": "folder", "target": "Music"})
    assert store.delete("A1B2C3D4") is True
    assert store.get("A1B2C3D4") is None
    assert store.delete("A1B2C3D4") is False


def test_invalid_card_value_is_rejected(tmp_path):
    store = CardStore(tmp_path / "cards.yaml")
    with pytest.raises(CardError):
        store.upsert("A1B2C3D4", {"kind": "folder", "target": "Music", "second_swipe": "explode"})


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def test_settings_defaults_are_valid(tmp_path):
    store = SettingsStore(tmp_path / "settings.yaml")
    assert store.problems == []
    assert store.get("playback.max_volume") == 85


def test_settings_reject_invalid_update_and_keep_old_value(tmp_path):
    store = SettingsStore(tmp_path / "settings.yaml")
    with pytest.raises(SettingsError):
        store.update({"playback": {"max_volume": 250}})
    assert store.get("playback.max_volume") == 85


def test_startup_volume_above_max_is_rejected(tmp_path):
    store = SettingsStore(tmp_path / "settings.yaml")
    with pytest.raises(SettingsError):
        store.update({"playback": {"startup_volume": 90, "max_volume": 70}})


def test_unknown_keys_are_kept(tmp_path):
    """A hand-added key must survive a UI edit - people keep notes in this file."""
    path = tmp_path / "settings.yaml"
    path.write_text("box:\n  name: Kinderzimmer\nmy_note: keep me\n", encoding="utf-8")
    store = SettingsStore(path)
    store.update({"playback": {"default_mode": "hold"}})
    assert "my_note" in path.read_text()


def test_parent_pin_hash_and_check():
    stored = password_hash("1234")
    assert stored.startswith("pbkdf2_sha256$")
    assert password_matches("1234", stored)
    assert not password_matches("4321", stored)
    assert not password_matches("1234", "garbage")


def test_warning_for_resume_plus_restart_on_second_swipe(tmp_path):
    """The spec's example: warn instead of letting the second swipe look dead."""
    store = SettingsStore(tmp_path / "settings.yaml")
    store.update({"playback": {"default_resume": "resume", "default_second_swipe": "restart"}})
    playback = store.section("playback")
    warnings = policy.settings_warnings(policy.Defaults(
        resume=playback["default_resume"], second_swipe=playback["default_second_swipe"],
    ))
    assert any(w.code == "resume_vs_second_swipe_restart" for w in warnings)


# ---------------------------------------------------------------------------
# Library
# ---------------------------------------------------------------------------
@pytest.fixture()
def library(tmp_path):
    audio = tmp_path / "audio"
    playlists = tmp_path / "playlists"
    (audio / "Kids" / "Peppa").mkdir(parents=True)
    (audio / "Kids" / "Peppa" / "01.mp3").write_bytes(b"x")
    (audio / "Kids" / "Peppa" / "02.mp3").write_bytes(b"x")
    (audio / "Kids" / "notes.txt").write_text("ignored")
    playlists.mkdir()
    (playlists / "mix.m3u").write_text("#EXTM3U\nKids/Peppa/01.mp3\nhttp://radio.example.org/s\n")
    return Library(audio, playlists, [".mp3", ".flac"])


def test_folder_tree_always_has_the_root(library, tmp_path):
    tree = library.tree()
    assert tree[0]["path"] == ""
    paths = [item["path"] for item in tree]
    assert "Kids" in paths and "Kids/Peppa" in paths


def test_listing_hides_non_audio(library):
    listing = library.list_dir("Kids")
    assert [f["name"] for f in listing["folders"]] == ["Peppa"]
    assert listing["files"] == []


def test_tracks_are_sorted_and_relative(library):
    assert library.tracks("Kids/Peppa") == ["Kids/Peppa/01.mp3", "Kids/Peppa/02.mp3"]


def test_playlist_with_urls(library):
    tracks = library.playlist_tracks("mix.m3u")
    assert tracks == ["Kids/Peppa/01.mp3", "http://radio.example.org/s"]


def test_safe_join_blocks_traversal(library, tmp_path):
    with pytest.raises(LibraryError):
        safe_join(tmp_path / "audio", "../secret")


def test_upload_does_not_overwrite(library):
    saved = library.save_upload("Kids/Peppa", "01.mp3", io.BytesIO(b"new"))
    assert saved == "Kids/Peppa/01 (1).mp3"


def test_upload_rejects_wrong_type(library):
    with pytest.raises(LibraryError):
        library.save_upload("", "virus.exe", io.BytesIO(b"x"))


def test_rename_move_delete(library):
    library.create_folder("", "New")
    library.move("Kids/Peppa/01.mp3", "New")
    assert (library.audio_dir / "New" / "01.mp3").exists()
    library.rename("New", "Newer")
    assert (library.audio_dir / "Newer").exists()
    library.delete("Newer")
    assert not (library.audio_dir / "Newer").exists()
    with pytest.raises(LibraryError):
        library.delete("")
