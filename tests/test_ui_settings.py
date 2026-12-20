from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from litestar import Litestar
from litestar.testing import TestClient

from server import app as srv
from server import ui_settings
from server.ui_settings import UiSettings


def _client() -> TestClient[Litestar]:
    return TestClient(app=srv.app)


@pytest.fixture(autouse=True)
def settings_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the settings file at a temp dir so tests never touch the real $HOME."""
    path = tmp_path / ".workbench" / "ui.json"
    monkeypatch.setattr(ui_settings, "UI_SETTINGS_PATH", path)
    return path


# ── persistence ────────────────────────────────────────────────────────────────


def test_defaults_when_unset() -> None:
    assert ui_settings.load_ui_settings() == UiSettings()


def test_save_then_load_round_trips(settings_path: Path) -> None:
    ui_settings.save_ui_settings(UiSettings(theme="dark"))
    assert settings_path.exists()
    assert ui_settings.load_ui_settings() == UiSettings(theme="dark")

    ui_settings.save_ui_settings(UiSettings(theme="solarized-dark"))
    assert ui_settings.load_ui_settings() == UiSettings(theme="solarized-dark")


def test_save_creates_parent_dir(settings_path: Path) -> None:
    assert not settings_path.parent.exists()
    ui_settings.save_ui_settings(UiSettings())
    assert settings_path.parent.is_dir()


def test_save_leaves_no_temp_file_behind(settings_path: Path) -> None:
    ui_settings.save_ui_settings(UiSettings())
    assert [p.name for p in settings_path.parent.iterdir()] == ["ui.json"]


def test_unknown_keys_are_ignored(settings_path: Path) -> None:
    """A file written by a newer build must not break an older one -- nor one written by an older
    build, which kept the side panel in here as a global setting."""
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps({"theme": "dark", "side_panel": True, "side_panel_url": "/proxy/1/", "some_future_setting": 7})
    )
    assert ui_settings.load_ui_settings() == UiSettings(theme="dark")


def test_missing_key_falls_back_to_default(settings_path: Path) -> None:
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(json.dumps({"some_future_setting": 7}))
    assert ui_settings.load_ui_settings() == UiSettings()


def test_malformed_file_raises(settings_path: Path) -> None:
    """Loud beats a toggle that silently forgets what the user set."""
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text("{not json")
    with pytest.raises(json.JSONDecodeError):
        ui_settings.load_ui_settings()


# ── HTTP API ───────────────────────────────────────────────────────────────────


def test_get_settings_reports_default() -> None:
    resp = _client().get("/api/ui/settings")
    assert resp.status_code == 200
    assert resp.json() == {"theme": "solarized-light"}


def test_post_settings_persists(settings_path: Path) -> None:
    client = _client()
    resp = client.post("/api/ui/settings", json={"theme": "dark"})
    assert resp.status_code == 200
    assert resp.json() == {"theme": "dark"}
    assert client.get("/api/ui/settings").json() == {"theme": "dark"}
    assert ui_settings.load_ui_settings() == UiSettings(theme="dark")


def test_post_without_any_known_key_is_400() -> None:
    client = _client()
    assert client.post("/api/ui/settings", json={}).status_code == 400
    assert client.post("/api/ui/settings", json={"nope": 1}).status_code == 400
    # The side panel moved to /api/side-panel; the old key is not quietly accepted here.
    assert client.post("/api/ui/settings", json={"side_panel": True}).status_code == 400


# ── themes ─────────────────────────────────────────────────────────────────────


def test_theme_defaults_to_solarized_light() -> None:
    assert ui_settings.DEFAULT_THEME == "solarized-light"
    assert ui_settings.load_ui_settings().theme == "solarized-light"


def test_dark_round_trips() -> None:
    """The non-default schemes have to survive a save; the default would pass either way."""
    ui_settings.save_ui_settings(UiSettings(theme="dark"))
    assert ui_settings.load_ui_settings().theme == "dark"


def test_saving_unknown_theme_raises() -> None:
    with pytest.raises(ValueError):
        ui_settings.save_ui_settings(UiSettings(theme="chartreuse"))


def test_loading_unknown_theme_raises(settings_path: Path) -> None:
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(json.dumps({"theme": "chartreuse"}))
    with pytest.raises(ValueError):
        ui_settings.load_ui_settings()


def test_post_theme_persists() -> None:
    resp = _client().post("/api/ui/settings", json={"theme": "solarized-light"})
    assert resp.status_code == 200
    assert resp.json()["theme"] == "solarized-light"
    assert ui_settings.load_ui_settings().theme == "solarized-light"


def test_post_unknown_theme_is_400_and_changes_nothing() -> None:
    client = _client()
    client.post("/api/ui/settings", json={"theme": "solarized-dark"})
    assert client.post("/api/ui/settings", json={"theme": "chartreuse"}).status_code == 400
    assert ui_settings.load_ui_settings().theme == "solarized-dark"


def test_theme_names_match_the_client() -> None:
    """The theme list is duplicated in Python, JS and CSS; a comment alone wouldn't keep them honest.

    A name the server accepts but the client can't paint would silently render an unstyled UI.
    """
    root = Path(__file__).parent.parent

    js = (root / "ui" / "src" / "themes.js").read_text()
    # keys of the THEMES map, e.g.   'solarized-light': {
    js_names = set(re.findall(r"^\s*'([a-z0-9-]+)':\s*\{$", js, re.MULTILINE))
    assert js_names == set(ui_settings.THEMES)

    css = (root / "src" / "server" / "static" / "themes.css").read_text()
    css_names = set(re.findall(r'\[data-theme="([a-z0-9-]+)"\]', css))
    # the default theme is the bare :root block rather than an attribute selector
    assert css_names == set(ui_settings.THEMES) - {ui_settings.DEFAULT_THEME}


def test_index_carries_the_theme_for_a_flash_free_load() -> None:
    client = _client()
    assert 'data-theme="solarized-light"' in client.get("/").text

    client.post("/api/ui/settings", json={"theme": "dark"})
    body = client.get("/").text
    assert 'data-theme="dark"' in body
    # the client is told too, so it can populate the picker without a second round trip
    assert '"theme": "dark"' in body
