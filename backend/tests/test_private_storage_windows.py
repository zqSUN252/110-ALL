"""Windows regression checks for the real private storage policy (MIG-03/04)."""
import os
from pathlib import Path

import pytest

from app.private_storage import protect_private_root

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows filesystem ACLs")


def descriptor(path):
    import win32security as security

    return security.GetFileSecurity(str(path), security.OWNER_SECURITY_INFORMATION
                                    | security.DACL_SECURITY_INFORMATION)


def assert_private(path):
    import ntsecuritycon
    import win32api
    import win32con
    import win32security as security
    from contextlib import closing

    with closing(security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)) as token:
        owner = security.GetTokenInformation(token, security.TokenUser)[0]
    sd = descriptor(path)
    assert sd.GetSecurityDescriptorOwner() == owner
    assert sd.GetSecurityDescriptorControl()[0] & security.SE_DACL_PROTECTED
    acl = sd.GetSecurityDescriptorDacl()
    assert acl.GetAceCount() == 1
    inherit = security.CONTAINER_INHERIT_ACE | security.OBJECT_INHERIT_ACE if path.is_dir() else 0
    assert acl.GetAce(0) == ((security.ACCESS_ALLOWED_ACE_TYPE, inherit), ntsecuritycon.FILE_ALL_ACCESS, owner)


def test_current_owner_can_protect_directory_without_write_owner(tmp_path):
    import ntsecuritycon as rights
    import win32security as security

    root = tmp_path / "owned"
    root.mkdir()
    sd = descriptor(root)
    acl = security.ACL()
    acl.AddAccessAllowedAce(security.ACL_REVISION, rights.FILE_ALL_ACCESS & ~rights.WRITE_OWNER,
                            sd.GetSecurityDescriptorOwner())
    sd.SetSecurityDescriptorDacl(True, acl, False)
    security.SetFileSecurity(str(root), security.DACL_SECURITY_INFORMATION
                             | security.PROTECTED_DACL_SECURITY_INFORMATION, sd)
    assert not (descriptor(root).GetSecurityDescriptorDacl().GetAce(0)[1] & rights.WRITE_OWNER)
    protect_private_root(root)
    assert_private(root)


def test_long_path_is_protected_without_rewriting_contents(tmp_path, monkeypatch):
    import win32security

    root = tmp_path / "nested"
    deep = Path("\\\\?\\" + str(root)) / ("a" * 120) / ("b" * 120)
    file = deep / "sample.txt"
    deep.mkdir(parents=True)
    try:
        file.write_bytes(b"synthetic")
        assert len(str(file)) > 264
        protect_private_root(root)
        for entry in (root, deep.parent, deep, file):
            assert_private(entry)
        monkeypatch.setattr(win32security, "SetKernelObjectSecurity",
                            lambda *_: pytest.fail("Already correct ACL was rewritten"))
        protect_private_root(root)
        assert file.read_bytes() == b"synthetic"
    finally:
        file.unlink(missing_ok=True)
        deep.rmdir()
        deep.parent.rmdir()


def test_junction_is_refused_without_touching_target(tmp_path):
    import _winapi

    root = tmp_path / "private"
    root.mkdir()
    target = tmp_path / "outside"
    target.mkdir()
    other = target / "untouched"
    other.write_bytes(b"original")
    link = root / "alias"
    before = [bytes(descriptor(item)) for item in (target, other)]
    _winapi.CreateJunction(str(target), str(link))
    try:
        with pytest.raises(RuntimeError, match="Reparse point"):
            protect_private_root(root)
        assert link.is_junction()
        assert [bytes(descriptor(item)) for item in (target, other)] == before
        assert other.read_bytes() == b"original"
    finally:
        link.rmdir()


def test_external_hard_link_is_refused(tmp_path):
    root = tmp_path / "private"
    root.mkdir()
    outside = tmp_path / "external"
    outside.write_bytes(b"synthetic")
    before = bytes(descriptor(outside))
    (root / "alias").hardlink_to(outside)
    with pytest.raises(RuntimeError, match="Hard link"):
        protect_private_root(root)
    assert bytes(descriptor(outside)) == before


def test_junction_above_new_storage_does_not_create_external_directories(tmp_path):
    import _winapi

    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / "redirect"
    _winapi.CreateJunction(str(outside), str(link))
    try:
        with pytest.raises(RuntimeError, match="Reparse point"):
            protect_private_root(link / "new" / "private")
        assert not list(outside.iterdir())
    finally:
        link.rmdir()


@pytest.mark.parametrize("filename,allowed", [("a" * 32 + ".upload", True),
                                                ("b" * 32 + ".zip", True),
                                                ("saved.zip", False)])
def test_only_finished_sibling_upload_can_disappear(tmp_path, monkeypatch, filename, allowed):
    import win32file

    root = tmp_path / "source-inputs"
    root.mkdir()
    file = root / filename
    file.write_bytes(b"temporary")
    original = win32file.CreateFile

    def disappear(name, *args):
        if Path(name).name == filename:
            file.unlink()
        return original(name, *args)

    monkeypatch.setattr(win32file, "CreateFile", disappear)
    if allowed:
        protect_private_root(root)
    else:
        with pytest.raises(RuntimeError, match="WinError 2"):
            protect_private_root(root)
    assert not file.exists()


def test_failed_acl_readback_blocks_startup(tmp_path, monkeypatch):
    import win32security

    root = tmp_path / "unprotected"
    root.mkdir()
    monkeypatch.setattr(win32security, "SetKernelObjectSecurity", lambda *_: None)
    with pytest.raises(RuntimeError, match="validation failed"):
        protect_private_root(root)


@pytest.mark.parametrize(("name", "running", "allowed"), [
    ("12345", True, True),
    ("12345_fsm", True, True),
    ("pg_internal.init", True, True),
    ("12345", False, False),
    ("records.zip", True, False),
])
def test_live_database_reclaims_relation_during_scan(tmp_path, monkeypatch, name, running, allowed):
    import win32file

    cluster = tmp_path / "postgres17"
    database = cluster / "base" / "123"
    database.mkdir(parents=True)
    for directory in (cluster, database):
        (directory / "PG_VERSION").write_text("17")
    if running:
        (cluster / "postmaster.pid").write_text("synthetic")
    relation = database / name
    relation.touch()
    durable = database / "23456"
    durable.write_bytes(b"existing")
    original = win32file.CreateFile

    def checkpoint(path, *args):
        if Path(path).name == name:
            relation.unlink()
        return original(path, *args)

    monkeypatch.setattr(win32file, "CreateFile", checkpoint)
    if allowed:
        protect_private_root(tmp_path)
        assert_private(durable)
    else:
        with pytest.raises(RuntimeError, match="WinError 2"):
            protect_private_root(tmp_path)
    assert not relation.exists()
    assert durable.read_bytes() == b"existing"


def test_access_denied_on_an_upload_is_never_ignored(tmp_path, monkeypatch):
    import pywintypes
    import win32file

    root = tmp_path / "source-inputs"
    root.mkdir()
    path = root / ("d" * 32 + ".zip")
    path.touch()
    original = win32file.CreateFile

    def denied(name, *args):
        if Path(name).name == path.name:
            raise pywintypes.error(5, "CreateFile", "denied")
        return original(name, *args)

    monkeypatch.setattr(win32file, "CreateFile", denied)
    with pytest.raises(RuntimeError, match="WinError 5"):
        protect_private_root(root)
