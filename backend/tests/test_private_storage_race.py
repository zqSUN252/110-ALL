"""Deterministic upload hand-off during a private directory scan."""
from pathlib import Path

import pytest

from app.private_storage import _protect_posix


@pytest.mark.parametrize("phase", ["lstat", "chmod"])
@pytest.mark.parametrize("suffix", [".upload", ".zip"])
def test_sibling_upload_finishes_during_scan(tmp_path, monkeypatch, phase, suffix):
    root = tmp_path / "source-inputs"
    root.mkdir()
    sibling = root / ("a" * 32 + suffix)
    sibling.write_bytes(b"temporary")
    stable = root / "existing"
    stable.write_bytes(b"existing")
    original = getattr(Path, phase)
    touched = []

    def finish_upload(path, *args, **kwargs):
        if path == sibling and not touched:
            touched.append(path)
            if suffix == ".upload":
                path.rename(path.with_suffix(".zip"))
            else:
                path.unlink()
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, phase, finish_upload)
    _protect_posix(root, root.stat().st_uid)
    assert touched == [sibling]
    assert stable.read_bytes() == b"existing"
    if suffix == ".upload":
        assert sibling.with_suffix(".zip").read_bytes() == b"temporary"


def test_unexpected_disappearance_is_not_ignored(tmp_path, monkeypatch):
    root = tmp_path / "source-inputs"
    root.mkdir()
    target = root / "persistent"
    target.write_bytes(b"existing")
    original = Path.lstat

    def disappear(path):
        if path == target:
            path.unlink()
        return original(path)

    monkeypatch.setattr(Path, "lstat", disappear)
    with pytest.raises(FileNotFoundError):
        _protect_posix(root, root.stat().st_uid)


def test_foreign_owner_is_still_rejected(tmp_path):
    with pytest.raises(RuntimeError, match="foreign owner"):
        _protect_posix(tmp_path, tmp_path.stat().st_uid + 1)
