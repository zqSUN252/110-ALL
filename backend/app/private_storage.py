"""One fail-closed private-storage ACL policy for API and runtime initialization."""
from contextlib import closing
import os
from pathlib import Path
import re
import stat


def protect_private_root(path: Path):
    path = Path(path).absolute()
    if os.name == 'nt':
        _protect_windows(_extended_path(path))
    else:
        path.mkdir(parents=True, exist_ok=True)
        _protect_posix(path, os.geteuid())


def _extended_path(path):
    """Win32 wide APIs require the extended prefix even on older Windows setups."""
    name = os.path.normpath(path)
    if name.startswith('\\\\?\\'):
        return Path(name)
    if name.startswith('\\\\'):
        return Path('\\\\?\\UNC\\' + name[2:])
    return Path('\\\\?\\' + name)


def _confirmed_missing(item):
    try:
        item.lstat()
    except FileNotFoundError:
        return True
    return False


def _database_dir(root, directory):
    """Only recognize the local running PG layout, never arbitrary numbered files."""
    if not directory.name.isdecimal() or directory.parent.name != 'base':
        return False
    cluster = directory.parent.parent
    if cluster.name != 'postgres17' or not cluster.is_relative_to(root):
        return False
    for marker in (cluster / 'postmaster.pid', cluster / 'PG_VERSION', directory / 'PG_VERSION'):
        try:
            metadata = marker.lstat()
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
    return True


def _protect_windows(root):
    import ntsecuritycon as rights
    import pywintypes
    import win32api
    import win32con
    import win32file
    import win32security as security

    info = security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION
    # The owner already has WRITE_DAC. Requesting WRITE_OWNER just to assign the
    # same owner fails on ordinary directories created with inherited Modify.
    access = rights.READ_CONTROL | rights.WRITE_DAC | rights.FILE_READ_ATTRIBUTES
    flags = win32file.FILE_FLAG_OPEN_REPARSE_POINT | win32file.FILE_FLAG_BACKUP_SEMANTICS

    def policy(directory):
        inherit = security.CONTAINER_INHERIT_ACE | security.OBJECT_INHERIT_ACE if directory else 0
        acl = security.ACL()
        acl.AddAccessAllowedAceEx(security.ACL_REVISION, inherit, rights.FILE_ALL_ACCESS, owner)
        sd = security.SECURITY_DESCRIPTOR()
        sd.SetSecurityDescriptorDacl(True, acl, False)
        sd.SetSecurityDescriptorControl(security.SE_DACL_PROTECTED, security.SE_DACL_PROTECTED)
        return sd, acl.GetAce(0)

    def valid(handle, expected):
        sd = security.GetKernelObjectSecurity(handle, info)
        if sd.GetSecurityDescriptorOwner() != owner:
            raise RuntimeError('Private storage has a foreign owner; startup refused')
        acl = sd.GetSecurityDescriptorDacl()
        return (sd.GetSecurityDescriptorControl()[0] & security.SE_DACL_PROTECTED
                and acl is not None and acl.GetAceCount() == 1 and acl.GetAce(0) == expected)

    def visit(item, transient=False):
        # Keep the directory open without delete sharing while walking its
        # children. Inspect and update the very same object, never a link target.
        share = win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE
        if transient:
            share |= win32con.FILE_SHARE_DELETE
        try:
            handle = win32file.CreateFile(str(item), access, share, None,
                                         win32con.OPEN_EXISTING, flags, None)
        except pywintypes.error as exc:
            if exc.winerror == 2 and transient and _confirmed_missing(item):
                return
            raise
        with closing(handle):
            metadata = win32file.GetFileInformationByHandle(handle)
            attrs, link_count = metadata[0], metadata[7]
            if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise RuntimeError('Reparse point in private storage; startup refused')
            directory = bool(attrs & stat.FILE_ATTRIBUTE_DIRECTORY)
            if not directory and link_count != 1:
                raise RuntimeError('Hard link in private storage; startup refused')
            descriptor, expected = policies[directory]
            if not valid(handle, expected):
                security.SetKernelObjectSecurity(handle, security.DACL_SECURITY_INFORMATION
                                                 | security.PROTECTED_DACL_SECURITY_INFORMATION, descriptor)
                if not valid(handle, expected):
                    raise RuntimeError('Private ACL validation failed; startup refused')
            if directory:
                # Stream large clusters. PostgreSQL drops relation files during
                # checkpoints and rebuilds pg_internal.init during schema changes.
                # Still check every extant file and every access-denied error.
                uploads = item == root and root.name == 'source-inputs'
                database = _database_dir(root, item)
                with os.scandir(item) as entries:
                    for entry in entries:
                        volatile = ((uploads and re.fullmatch(r'[a-f0-9]{32}\.(upload|zip)', entry.name))
                                    or (database and re.fullmatch(
                                        r'(?:[0-9]+(?:_(?:fsm|vm|init))?|pg_internal\.init)(?:\.[0-9]+)?',
                                        entry.name)))
                        visit(item / entry.name, volatile and entry.is_file(follow_symlinks=False))

    try:
        with closing(security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)) as token:
            owner = security.GetTokenInformation(token, security.TokenUser)[0]
        policies = {directory: policy(directory) for directory in (False, True)}
        # OPEN_REPARSE_POINT protects the final component. Check existing
        # ancestors before mkdir can create anything through an earlier link.
        for parent in reversed(root.parents):
            try:
                attributes = parent.lstat().st_file_attributes
            except FileNotFoundError:
                break
            if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise RuntimeError('Reparse point above private storage; startup refused')
        root.mkdir(parents=True, exist_ok=True)
        visit(root)
    except (pywintypes.error, OSError) as exc:
        raise RuntimeError(f'Cannot enforce private storage ACL (WinError {exc.winerror}); startup refused') from None


def _protect_posix(path, owner):
    pending = [path]
    while pending:
        item = pending.pop()
        try:
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or info.st_uid != owner:
                raise RuntimeError('Private storage contains symlink or foreign owner; startup refused')
            directory = stat.S_ISDIR(info.st_mode)
            item.chmod(0o700 if directory else 0o600)
            if directory:
                pending.extend(item.iterdir())
        except FileNotFoundError:
            # A concurrent request can rename or remove its own transient
            # archive between iterdir and lstat/chmod. Never ignore a missing
            # root, a different entry, or permission and ownership errors.
            if not (path.name == 'source-inputs' and item.parent == path
                    and re.fullmatch(r'[a-f0-9]{32}\.(upload|zip)', item.name)
                    and not item.exists() and not item.is_symlink()):
                raise
