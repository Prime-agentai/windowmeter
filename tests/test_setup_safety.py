"""`setup --write` must not degrade the file it edits (it often holds tokens in `env`)."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from windowmeter.cli import main


def _setup(path: Path, *extra: str) -> int:
    return main(["setup", "--settings", str(path), *extra])


def test_keeps_permission_bits(tmp_path: Path) -> None:
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"env": {"TOKEN": "x"}}))
    f.chmod(0o600)
    assert _setup(f, "--write") == 0
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert "statusline" in json.loads(f.read_text())["statusLine"]["command"]


def test_non_ascii_text_is_written_as_typed(tmp_path: Path) -> None:
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"note": "héllo ✓"}, ensure_ascii=False), encoding="utf-8")
    assert _setup(f, "--write") == 0
    text = f.read_text(encoding="utf-8")
    assert "héllo ✓" in text and "\\u00e9" not in text


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_symlinked_file_stays_a_symlink(tmp_path: Path) -> None:
    real = tmp_path / "dot" / "real.json"
    real.parent.mkdir()
    real.write_text("{}")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    assert _setup(link, "--write") == 0
    assert link.is_symlink()
    assert "statusLine" in json.loads(real.read_text())


def test_non_utf8_file_is_a_one_line_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "bad.json"
    f.write_bytes(b"\xff\xfe{}")
    assert _setup(f) == 1
    err = capsys.readouterr().err
    assert "cannot read" in err and "Traceback" not in err
    assert f.read_bytes() == b"\xff\xfe{}"


@pytest.mark.skipif(sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs a directory the process cannot write to")
def test_unwritable_directory_is_a_one_line_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    d = tmp_path / "ro"
    d.mkdir()
    d.chmod(0o500)
    try:
        assert _setup(d / "s.json", "--write") == 1
    finally:
        d.chmod(0o700)
    err = capsys.readouterr().err
    assert "cannot write" in err and "nothing was changed" in err
    assert list(d.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs a file the process cannot replace")
def test_failed_write_leaves_original_and_no_tmp(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "s.json"
    f.write_text('{"keep": 1}')
    # backup succeeds (a readable copy in a writable dir), then block the tmp file name with a directory
    (tmp_path / "s.windowmeter.tmp").mkdir()
    assert _setup(f, "--write") == 1
    assert json.loads(f.read_text()) == {"keep": 1}
    assert "cannot write" in capsys.readouterr().err
