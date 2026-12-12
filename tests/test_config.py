"""Unit tests for nvfeed settings, nvchecker config parsing, merging, and subset export."""

from __future__ import annotations

import tomllib
from pathlib import Path

import nvchecker.core
import pytest

from nvfeed.nvconfig import (
    load_nvchecker_config,
    merge_configs,
    write_subset_nvchecker_config,
)
from nvfeed.settings import AppSettings, DatabaseSettings, load_settings, parse_duration

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestParseDuration:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("30s", 30),
            ("5m", 300),
            ("6h", 21600),
            ("1d", 86400),
            (" 15M ", 900),
            ("2H", 7200),
        ],
    )
    def test_valid_durations(self, raw: str, expected: int) -> None:
        assert parse_duration(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "   ",
            "0s",
            "-5m",
            "10",
            "10w",
            "abc",
            "1.5h",
            "s",
        ],
    )
    def test_invalid_durations_raise(self, raw: str) -> None:
        with pytest.raises(ValueError):
            parse_duration(raw)

    def test_non_string_raises(self) -> None:
        with pytest.raises(ValueError):
            parse_duration(123)  # type: ignore[arg-type]


class TestLoadSettings:
    def test_loads_example_settings_and_drops_blank_notify_urls(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("APPRISE_DEFAULT_URL", raising=False)
        monkeypatch.setenv("APPRISE_HEALTH_URL", "tgram://token/chat")

        example_path = REPO_ROOT / "config" / "nvfeed.toml.example"
        settings = load_settings(example_path)

        assert settings.config_path == example_path
        assert settings.server.port == 8000
        assert settings.nvchecker.auto_reload is True
        assert settings.database.retention == "30d"
        assert settings.database.cleanup_interval == "1d"
        assert settings.defaults.interval == "6h"
        assert settings.notify.groups["default"] == []
        assert settings.notify.groups["health"] == ["tgram://token/chat"]
        assert "vscode" in settings.packages
        assert settings.packages["vscode"].name == "Visual Studio Code"

    def test_expands_env_vars_and_preserves_non_blank_urls(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SITE_TITLE", "My Release Radar")
        monkeypatch.setenv("URL_A", "discord://123/abc")
        monkeypatch.setenv("URL_BLANK", "   ")
        monkeypatch.delenv("URL_UNSET", raising=False)

        cfg = tmp_path / "nvfeed.toml"
        cfg.write_text(
            """
[server]
site_title = "${SITE_TITLE}"

[notify.groups]
default = ["${URL_A}", "${URL_BLANK}", "${URL_UNSET}", "mailto://a:b@c"]
""",
            encoding="utf-8",
        )

        settings = load_settings(cfg)
        assert settings.server.site_title == "My Release Radar"
        assert settings.notify.groups["default"] == [
            "discord://123/abc",
            "mailto://a:b@c",
        ]

    def test_invalid_package_interval_rejected(self, tmp_path: Path) -> None:
        cfg = tmp_path / "nvfeed.toml"
        cfg.write_text(
            """
[packages.demo]
interval = "bad-interval"
""",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="Invalid interval"):
            load_settings(cfg)

    def test_database_retention_defaults_custom_and_disabled(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("EMPTY_RETENTION", raising=False)

        defaults = DatabaseSettings()
        assert defaults.path == Path("./data/nvfeed.db")
        assert defaults.retention == "30d"
        assert defaults.cleanup_interval == "1d"

        assert DatabaseSettings(retention=None).retention is None
        assert DatabaseSettings(retention="").retention is None
        assert DatabaseSettings(retention="   ").retention is None
        assert DatabaseSettings(retention=" 90d ", cleanup_interval=" 12h ") == DatabaseSettings(
            retention="90d",
            cleanup_interval="12h",
        )

        cfg_custom = tmp_path / "custom.toml"
        cfg_custom.write_text(
            """
[database]
path = "./custom.db"
retention = " 14d "
cleanup_interval = " 6h "
""",
            encoding="utf-8",
        )
        custom_settings = load_settings(cfg_custom)
        assert custom_settings.database.retention == "14d"
        assert custom_settings.database.cleanup_interval == "6h"

        for raw_retention in ('""', '"   "', '"${EMPTY_RETENTION}"'):
            cfg_disabled = tmp_path / "disabled.toml"
            cfg_disabled.write_text(
                f"""
[database]
retention = {raw_retention}
""",
                encoding="utf-8",
            )
            disabled_settings = load_settings(cfg_disabled)
            assert disabled_settings.database.retention is None
            assert disabled_settings.database.cleanup_interval == "1d"

    @pytest.mark.parametrize("bad_retention", ["0d", "-7d", "30", "1w", "invalid"])
    def test_database_invalid_retention_rejected(
        self, tmp_path: Path, bad_retention: str
    ) -> None:
        cfg = tmp_path / "bad_retention.toml"
        cfg.write_text(
            f"""
[database]
retention = "{bad_retention}"
""",
            encoding="utf-8",
        )
        with pytest.raises(ValueError):
            load_settings(cfg)

    @pytest.mark.parametrize("bad_interval", ["", "   ", "0s", "-1h", "daily"])
    def test_database_invalid_cleanup_interval_rejected(
        self, tmp_path: Path, bad_interval: str
    ) -> None:
        cfg = tmp_path / "bad_cleanup.toml"
        cfg.write_text(
            f"""
[database]
cleanup_interval = "{bad_interval}"
""",
            encoding="utf-8",
        )
        with pytest.raises(ValueError):
            load_settings(cfg)


class TestNvcheckerConfig:
    def test_example_nvchecker_toml_is_pure_native(self) -> None:
        example_path = REPO_ROOT / "config" / "nvchecker.toml.example"
        nv_cfg = load_nvchecker_config(example_path)

        assert set(nv_cfg.entries) == {"vscode", "neovim", "caddy", "uv"}
        assert nv_cfg.global_config["max_concurrency"] == 10
        assert nv_cfg.global_config["keyfile"] == "keyfile.toml"

        # Verify native nvchecker loads it cleanly with zero nvfeed-specific lock-in
        native_entries, native_opts = nvchecker.core.load_file(
            str(example_path), use_keymanager=False
        )
        assert set(native_entries.keys()) == {"vscode", "neovim", "caddy", "uv"}
        assert native_opts.max_concurrency == 10

    def test_skips_non_dict_sections_and_validates_source(self, tmp_path: Path) -> None:
        cfg_file = tmp_path / "nvchecker.toml"
        cfg_file.write_text(
            """
stray_scalar = "ignored"

[__config__]
max_concurrency = 5

[pkg_ok]
source = "pypi"
pypi = "httpx"
""",
            encoding="utf-8",
        )
        nv_cfg = load_nvchecker_config(cfg_file)
        assert list(nv_cfg.entries.keys()) == ["pkg_ok"]
        assert nv_cfg.entries["pkg_ok"].source == "pypi"

        bad_cfg = tmp_path / "bad_nvchecker.toml"
        bad_cfg.write_text(
            """
[missing_source]
github = "owner/repo"
""",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="missing a valid 'source' field"):
            load_nvchecker_config(bad_cfg)

    def test_merge_configs_defaults_silence_and_orphan_warnings(
        self, tmp_path: Path
    ) -> None:
        nv_path = tmp_path / "nvchecker.toml"
        nv_path.write_text(
            """
[pkg_default]
source = "pypi"

[pkg_silent]
source = "github"
github = "a/b"

[pkg_tagged]
source = "github"
github = "c/d"
""",
            encoding="utf-8",
        )
        feed_path = tmp_path / "nvfeed.toml"
        feed_path.write_text(
            """
[defaults]
interval = "2h"
notify = ["default", "ops"]

[packages.pkg_silent]
name = "Silent Pkg"
interval = "30m"
notify = []

[packages.pkg_tagged]
tags = ["cli", "tools"]

[packages.orphan_pkg]
name = "Orphan"
""",
            encoding="utf-8",
        )

        nv_cfg = load_nvchecker_config(nv_path)
        settings = load_settings(feed_path)
        merged, warnings = merge_configs(nv_cfg, settings)

        assert set(merged.keys()) == {
            "pkg_default",
            "pkg_silent",
            "pkg_tagged",
        }
        # Omitted from nvfeed.toml -> works automatically with defaults
        assert merged["pkg_default"].name == "pkg_default"
        assert merged["pkg_default"].tags == []
        assert merged["pkg_default"].interval_seconds == 7200
        assert merged["pkg_default"].notify_groups == ["default", "ops"]

        # notify = [] means silent, notify = None inherits defaults
        assert merged["pkg_silent"].name == "Silent Pkg"
        assert merged["pkg_silent"].interval_seconds == 1800
        assert merged["pkg_silent"].notify_groups == []
        assert merged["pkg_tagged"].notify_groups == ["default", "ops"]
        assert merged["pkg_tagged"].tags == ["cli", "tools"]

        # Orphan entry in nvfeed.toml produces a warning
        assert len(warnings) == 1
        assert "orphan_pkg" in warnings[0]

    def test_legacy_category_in_nvfeed_toml_is_ignored(self, tmp_path: Path) -> None:
        nv_path = tmp_path / "nvchecker.toml"
        nv_path.write_text(
            """
[vscode]
source = "github"
github = "microsoft/vscode"

[legacy_only]
source = "pypi"
pypi = "httpx"
""",
            encoding="utf-8",
        )
        feed_path = tmp_path / "nvfeed.toml"
        feed_path.write_text(
            """
[defaults]
interval = "4h"
category = "tools"
notify = ["default"]

[packages.vscode]
name = "VS Code"
category = "editors"
tags = ["editor", "ide"]

[packages.legacy_only]
category = "python"
""",
            encoding="utf-8",
        )

        nv_cfg = load_nvchecker_config(nv_path)
        settings = load_settings(feed_path)
        assert "category" not in settings.defaults.model_dump()
        assert "category" not in settings.packages["vscode"].model_dump()
        assert settings.packages["vscode"].tags == ["editor", "ide"]
        assert settings.packages["legacy_only"].tags == []

        merged, warnings = merge_configs(nv_cfg, settings)
        assert warnings == []
        assert merged["vscode"].name == "VS Code"
        assert merged["vscode"].tags == ["editor", "ide"]
        assert "category" not in merged["vscode"].model_dump()
        assert merged["legacy_only"].tags == []
        assert merged["legacy_only"].interval_seconds == 14400

    def test_write_subset_nvchecker_config_resolves_keyfile_and_never_mutates_source(
        self, tmp_path: Path
    ) -> None:
        src_dir = tmp_path / "configs"
        src_dir.mkdir()
        keyfile = src_dir / "keyfile.toml"
        keyfile.write_text('[keys]\n"github.com" = "secret"\n', encoding="utf-8")

        nv_path = src_dir / "nvchecker.toml"
        original_toml = """
[__config__]
max_concurrency = 4
keyfile = "keyfile.toml"
oldver = "old.json"
newver = "new.json"

[alpha]
source = "manual"
manual = "1.0.0"

[beta]
source = "manual"
manual = "2.0.0"
"""
        nv_path.write_text(original_toml, encoding="utf-8")
        nv_cfg = load_nvchecker_config(nv_path)

        out_dir = tmp_path / "run_tmp"
        cfg_path, oldver_path, newver_path = write_subset_nvchecker_config(
            nv_cfg, ["beta"], out_dir
        )

        assert cfg_path.exists()
        assert oldver_path == out_dir / "oldver.json"
        assert newver_path == out_dir / "newver.json"

        parsed = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        assert parsed["__config__"]["max_concurrency"] == 4
        assert parsed["__config__"]["keyfile"] == str(keyfile.resolve())
        assert parsed["__config__"]["oldver"] == str(oldver_path)
        assert parsed["__config__"]["newver"] == str(newver_path)
        assert "alpha" not in parsed
        assert parsed["beta"]["manual"] == "2.0.0"

        # Native nvchecker loads subset config with keymanager cleanly
        entries, opts = nvchecker.core.load_file(str(cfg_path), use_keymanager=True)
        assert list(entries.keys()) == ["beta"]
        assert opts.keymanager.get_key("github.com") == "secret"

        # Original nvchecker.toml is completely untouched
        assert nv_path.read_text(encoding="utf-8") == original_toml

    def test_write_subset_omits_missing_keyfile_and_rejects_unknown_id(
        self, tmp_path: Path
    ) -> None:
        nv_path = tmp_path / "nvchecker.toml"
        nv_path.write_text(
            """
[__config__]
keyfile = "nonexistent_keyfile.toml"

[alpha]
source = "manual"
manual = "1.0.0"
""",
            encoding="utf-8",
        )
        nv_cfg = load_nvchecker_config(nv_path)
        cfg_path, _, _ = write_subset_nvchecker_config(
            nv_cfg, ["alpha"], tmp_path / "subset"
        )
        parsed = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        assert "keyfile" not in parsed["__config__"]

        entries, _ = nvchecker.core.load_file(str(cfg_path), use_keymanager=True)
        assert list(entries.keys()) == ["alpha"]

        with pytest.raises(KeyError):
            write_subset_nvchecker_config(nv_cfg, ["missing"], tmp_path / "subset2")

    def test_default_app_settings_constructible(self) -> None:
        settings = AppSettings()
        assert settings.server.port == 8000
        assert settings.database.retention == "30d"
        assert settings.database.cleanup_interval == "1d"
        assert settings.defaults.notify == ["default"]
