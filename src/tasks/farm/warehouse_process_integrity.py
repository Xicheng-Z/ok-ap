"""Process-level compatibility check shared by the farm scanner and writer."""

import os
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from pywintypes import HANDLEType


def same_integrity(pid):
    import win32api
    import win32security

    def integrity(process_id):
        process = win32api.OpenProcess(0x1000, False, process_id)
        try:
            token = win32security.OpenProcessToken(process, 0x0008)
            try:
                result = win32security.GetTokenInformation(token, win32security.TokenIntegrityLevel)
                sid = result[0] if isinstance(result, tuple) else result
                return sid.GetSubAuthority(sid.GetSubAuthorityCount() - 1)
            finally:
                # The pywin32 stubs expose integer handles, but both calls return owning PyHANDLEs.
                cast("HANDLEType", token).Close()
        finally:
            cast("HANDLEType", process).Close()

    try:
        return integrity(pid) == integrity(os.getpid())
    except Exception:
        return False
