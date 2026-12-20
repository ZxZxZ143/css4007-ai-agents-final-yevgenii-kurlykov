"""Fail-closed execution of a verified installed executable on Windows."""

from __future__ import annotations

import ctypes
import ntpath
import os
import subprocess
import sys
from ctypes import wintypes

from deskpilot.policy.launch import (
    CatalogEntry,
    Decision,
    trusted_direct_launch,
    verify_publisher_signature,
)


def trusted_exe(goal: str, entry: CatalogEntry, decision: Decision, *, start: bool = False) -> bool:
    """Validate and optionally start a trusted app while holding file and directory handles."""
    if sys.platform != "win32" or decision.kind != "exe":
        return False
    handles: list[int] = []
    try:
        shell = ctypes.WinDLL("shell32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        shell.SHGetFolderPathW.argtypes = [
            wintypes.HWND,
            ctypes.c_int,
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
        ]
        shell.SHGetFolderPathW.restype = ctypes.c_long
        roots = []
        for folder in (0x26, 0x2A):
            buf = ctypes.create_unicode_buffer(32768)
            if shell.SHGetFolderPathW(None, folder, None, 0, buf) == 0 and buf.value:
                roots.append(buf.value)
        buf = ctypes.create_unicode_buffer(32768)
        local_appdata = buf.value if shell.SHGetFolderPathW(None, 0x1C, None, 0, buf) == 0 else ""
        path = decision.real
        parent = ntpath.dirname(path)
        if not roots or not os.path.isfile(path):
            return False
        # Disallow a junction or symlink anywhere in the path, including its parents.
        if ntpath.normcase(os.path.realpath(path)) != ntpath.normcase(ntpath.normpath(path)):
            return False
        kernel.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        invalid = ctypes.c_void_p(-1).value
        # Lock each ancestor against rename/delete and the executable against writes.
        directory = parent
        ancestors = []
        while directory and ntpath.dirname(directory) != directory:
            ancestors.append(directory)
            directory = ntpath.dirname(directory)
        for directory in reversed(ancestors):
            handle = kernel.CreateFileW(directory, 0, 3, None, 3, 0x02000000, None)
            if handle in (None, invalid):
                return False
            handles.append(handle)
        handle = kernel.CreateFileW(path, 0x80000000, 1, None, 3, 0x80, None)
        if handle in (None, invalid):
            return False
        handles.append(handle)
        # Recheck after locks are held to detect substitutions during acquisition.
        if ntpath.normcase(os.path.realpath(path)) != ntpath.normcase(ntpath.normpath(path)):
            return False
        if not trusted_direct_launch(
            goal,
            entry,
            decision,
            verify_signature=verify_publisher_signature,
            program_files=tuple(roots),
            local_appdata=local_appdata,
        ):
            return False
        if start:
            subprocess.Popen([path], executable=path, cwd=parent, shell=False)
        return True
    except (OSError, ValueError, AttributeError):
        return False
    finally:
        for handle in reversed(handles):
            kernel.CloseHandle(handle)
