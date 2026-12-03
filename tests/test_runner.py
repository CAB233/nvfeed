from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys
import textwrap

import pytest

from nvfeed.models import NvcheckerEntry
from nvfeed.nvconfig import NvcheckerConfig, load_nvchecker_config
from nvfeed.runner import run_nvchecker


def _make_fake_nvchecker(tmp_path: Path, body: str) -> str:
    script = tmp_path / "fake_nvchecker.py"
    script.write_text(f"#!{sys.executable}\n{textwrap.dedent(body)}", encoding="utf-8")
    os.chmod(script, 0o755)
    return str(script)


def _sample_nv_cfg(tmp_path: Path) -> tuple[NvcheckerConfig, Path, bytes]:
    orig_path = tmp_path / "nvchecker.toml"
    orig_content = textwrap.dedent(
        """\
        [__config__]
        max_concurrency = 4
        oldver = "oldver.json"
        newver = "newver.json"

        [vscode]
        source = "github"
        github = "microsoft/vscode"

        [neovim]
        source = "github"
        github = "neovim/neovim"

        [caddy]
        source = "github"
        github = "caddyserver/caddy"
        """
    )
    orig_path.write_text(orig_content, encoding="utf-8")
    cfg = load_nvchecker_config(orig_path)
    return cfg, orig_path, orig_path.read_bytes()


async def test_empty_pkg_ids_returns_empty(tmp_path: Path) -> None:
    cfg, _, _ = _sample_nv_cfg(tmp_path)
    results = await run_nvchecker(cfg, [], command="/nonexistent/command")
    assert results == {}


async def test_v2_newver_rich_fields_and_subset_isolation(tmp_path: Path) -> None:
    cfg, orig_path, orig_bytes = _sample_nv_cfg(tmp_path)
    captured_cfg = tmp_path / "seen_cfg.txt"
    fake_cmd = _make_fake_nvchecker(
        tmp_path,
        f"""\
        import json, sys, tomllib
        from pathlib import Path

        cfg_path = sys.argv[sys.argv.index("-c") + 1]
        data = tomllib.loads(Path(cfg_path).read_text(encoding="utf-8"))
        Path({str(captured_cfg)!r}).write_text(json.dumps(sorted(data.keys())), encoding="utf-8")

        newver_path = Path(data["__config__"]["newver"])
        newver_path.write_text(
            json.dumps({{
                "version": 2,
                "data": {{
                    "vscode": {{
                        "version": "1.96.2",
                        "url": "https://github.com/microsoft/vscode/releases/tag/1.96.2",
                        "gitref": "refs/tags/1.96.2",
                        "revision": "abc123",
                    }}
                }},
            }}),
            encoding="utf-8",
        )
        print(json.dumps({{
            "name": "vscode",
            "event": "updated",
            "version": "1.96.2",
            "raw_version": "v1.96.2",
            "level": "info",
        }}))
        """,
    )

    results = await run_nvchecker(cfg, ["vscode"], command=fake_cmd)

    assert set(results.keys()) == {"vscode"}
    res = results["vscode"]
    assert res.ok is True
    assert res.version == "1.96.2"
    assert res.raw_version == "v1.96.2"
    assert res.url == "https://github.com/microsoft/vscode/releases/tag/1.96.2"
    assert res.extra == {"gitref": "refs/tags/1.96.2", "revision": "abc123"}
    assert res.error is None

    # Original nvchecker.toml must never be modified and subset only contained vscode
    assert orig_path.read_bytes() == orig_bytes
    assert captured_cfg.read_text(encoding="utf-8") == '["__config__", "vscode"]'


async def test_newver_string_and_flat_dict_fallback(tmp_path: Path) -> None:
    cfg, _, _ = _sample_nv_cfg(tmp_path)
    fake_cmd = _make_fake_nvchecker(
        tmp_path,
        """\
        import json, sys, tomllib
        from pathlib import Path

        cfg_path = sys.argv[sys.argv.index("-c") + 1]
        data = tomllib.loads(Path(cfg_path).read_text(encoding="utf-8"))
        Path(data["__config__"]["newver"]).write_text(
            json.dumps({
                "vscode": "1.95.0",
                "neovim": {"version": "0.10.3", "url": "https://neovim.io"},
            }),
            encoding="utf-8",
        )
        """,
    )

    results = await run_nvchecker(cfg, ["vscode", "neovim"], command=fake_cmd)
    assert results["vscode"].ok is True
    assert results["vscode"].version == "1.95.0"
    assert results["vscode"].raw_version == "1.95.0"
    assert results["neovim"].ok is True
    assert results["neovim"].version == "0.10.3"
    assert results["neovim"].url == "https://neovim.io"


async def test_stdout_json_log_fallback_updated_and_uptodate(tmp_path: Path) -> None:
    cfg, _, _ = _sample_nv_cfg(tmp_path)
    fake_cmd = _make_fake_nvchecker(
        tmp_path,
        """\
        import json
        print(json.dumps({
            "name": "vscode",
            "event": "updated",
            "version": "1.97.0",
            "url": "https://vscode.dev",
            "tag": "v1.97.0",
        }))
        print(json.dumps({
            "name": "neovim",
            "event": "up-to-date",
            "version": "0.10.4",
        }))
        """,
    )

    results = await run_nvchecker(cfg, ["vscode", "neovim"], command=fake_cmd)
    assert results["vscode"].ok is True
    assert results["vscode"].version == "1.97.0"
    assert results["vscode"].url == "https://vscode.dev"
    assert results["vscode"].extra == {"tag": "v1.97.0"}

    assert results["neovim"].ok is True
    assert results["neovim"].version == "0.10.4"


async def test_partial_failure_captures_per_package_errors_and_missing(tmp_path: Path) -> None:
    cfg = NvcheckerConfig(
        global_config={},
        entries={
            "good": NvcheckerEntry(id="good", source="github", raw_config={"source": "github"}),
            "bad_exc": NvcheckerEntry(id="bad_exc", source="github", raw_config={"source": "github"}),
            "bad_err": NvcheckerEntry(id="bad_err", source="github", raw_config={"source": "github"}),
            "missing": NvcheckerEntry(id="missing", source="github", raw_config={"source": "github"}),
        },
        source_path=tmp_path / "nvchecker.toml",
    )

    fake_cmd = _make_fake_nvchecker(
        tmp_path,
        """\
        import json, sys, tomllib
        from pathlib import Path

        cfg_path = sys.argv[sys.argv.index("-c") + 1]
        data = tomllib.loads(Path(cfg_path).read_text(encoding="utf-8"))
        Path(data["__config__"]["newver"]).write_text(
            json.dumps({"version": 2, "data": {"good": {"version": "2.0.0"}}}),
            encoding="utf-8",
        )
        print(json.dumps({
            "name": "bad_exc",
            "level": "error",
            "event": "unexpected error happened",
            "exc_info": "Traceback (most recent call last):\\nhttpx.HTTPStatusError: 404 Not Found",
        }), file=sys.stderr)
        print(json.dumps({
            "name": "bad_err",
            "error": "rate limit exceeded",
        }))
        sys.exit(1)
        """,
    )

    results = await run_nvchecker(
        cfg,
        ["good", "bad_exc", "bad_err", "missing"],
        command=fake_cmd,
    )

    assert set(results.keys()) == {"good", "bad_exc", "bad_err", "missing"}
    assert results["good"].ok is True
    assert results["good"].version == "2.0.0"

    assert results["bad_exc"].ok is False
    assert results["bad_exc"].error is not None
    assert "404 Not Found" in results["bad_exc"].error

    assert results["bad_err"].ok is False
    assert results["bad_err"].error is not None
    assert "rate limit exceeded" in results["bad_err"].error

    assert results["missing"].ok is False
    assert results["missing"].error == "No result returned by nvchecker"


async def test_unknown_pkg_id_returns_error_without_spawning(tmp_path: Path) -> None:
    cfg, _, _ = _sample_nv_cfg(tmp_path)
    results = await run_nvchecker(cfg, ["does_not_exist"], command="/nonexistent/bin")
    assert set(results.keys()) == {"does_not_exist"}
    assert results["does_not_exist"].ok is False
    assert results["does_not_exist"].error is not None


async def test_timeout_kills_process_and_marks_timed_out(tmp_path: Path) -> None:
    cfg, _, _ = _sample_nv_cfg(tmp_path)
    fake_cmd = _make_fake_nvchecker(
        tmp_path,
        """\
        import time
        time.sleep(10)
        """,
    )

    results = await run_nvchecker(cfg, ["vscode"], command=fake_cmd, timeout=0.15)
    assert set(results.keys()) == {"vscode"}
    assert results["vscode"].ok is False
    assert results["vscode"].error is not None
    assert "timed out" in results["vscode"].error.lower()


async def test_missing_command_returns_error_results(tmp_path: Path) -> None:
    cfg, _, _ = _sample_nv_cfg(tmp_path)
    results = await run_nvchecker(cfg, ["vscode", "neovim"], command="/definitely/missing/nvchecker")
    assert set(results.keys()) == {"vscode", "neovim"}
    for pkg_id in ("vscode", "neovim"):
        assert results[pkg_id].ok is False
        assert "not found" in (results[pkg_id].error or "").lower()


async def test_real_nvchecker_cmd_source_offline(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    has_nvchecker = (
        shutil.which("nvchecker") is not None
        or (Path(sys.executable).parent / "nvchecker").is_file()
    )
    if not has_nvchecker:
        pytest.skip("nvchecker binary not installed")

    cfg_path = tmp_path / "nvchecker.toml"
    cfg_path.write_text(
        textwrap.dedent(
            """\
            [__config__]
            max_concurrency = 2

            [local_ok]
            source = "cmd"
            cmd = "echo v1.2.3"
            prefix = "v"

            [local_fail]
            source = "cmd"
            cmd = "echo boom >&2; exit 2"
            """
        ),
        encoding="utf-8",
    )
    cfg = load_nvchecker_config(cfg_path)
    with caplog.at_level("INFO", logger="nvfeed.runner"):
        results = await run_nvchecker(cfg, ["local_ok", "local_fail"], command="nvchecker")

    assert results["local_ok"].ok is True
    assert results["local_ok"].version == "1.2.3"
    assert results["local_ok"].extra == {}
    assert results["local_fail"].ok is False
    assert results["local_fail"].error is not None
    assert "boom" in results["local_fail"].error

    assert any("Running nvchecker for 2 package(s)" in r.message for r in caplog.records)
    assert any("nvchecker failed for 'local_fail'" in r.message and "boom" in r.message for r in caplog.records)
    assert any("1 ok, 1 failed" in r.message for r in caplog.records)
