"""Own a private Windows job for one model invocation and its workers."""
import asyncio
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess


_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_SUSPEND_RESUME = 0x0800
_CREATE_SUSPENDED = 0x00000004
_kernel = ctypes.WinDLL('kernel32', use_last_error=True)
_kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
_kernel.CreateJobObjectW.restype = wintypes.HANDLE
_kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel.OpenProcess.restype = wintypes.HANDLE
_kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
_kernel.AssignProcessToJobObject.restype = wintypes.BOOL
_kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
_kernel.TerminateJobObject.restype = wintypes.BOOL
_kernel.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel.CloseHandle.restype = wintypes.BOOL

# asyncio connects the pipes after creating the process. A fast launcher can
# start workers in that gap. Only pause it if we can resume it by handle.
_resume = getattr(ctypes.WinDLL('ntdll'), 'NtResumeProcess', None)
if _resume is not None:
    _resume.argtypes = [wintypes.HANDLE]
    _resume.restype = wintypes.LONG
START_FLAGS = _CREATE_SUSPENDED if _resume is not None else 0


def start(pid: int) -> int | None:
    """Put our paused launcher in its own job before it can create workers."""
    if _resume is None:
        return None
    rights = _PROCESS_SET_QUOTA | _PROCESS_TERMINATE | _PROCESS_SUSPEND_RESUME
    handle = _kernel.OpenProcess(rights, False, pid)
    if not handle:
        raise ctypes.WinError()
    try:
        job = _kernel.CreateJobObjectW(None, None)
        if job and not _kernel.AssignProcessToJobObject(job, handle):
            _kernel.CloseHandle(job)
            job = None
        if _resume(handle) < 0:
            if job:
                _kernel.CloseHandle(job)
            raise OSError('Could not start the model launcher')
        return job
    finally:
        _kernel.CloseHandle(handle)


async def _discard(stream: asyncio.StreamReader) -> None:
    try:
        while await stream.read(65536):
            pass
    except OSError:
        pass  # The worker may already have closed this pipe.


async def release(process: asyncio.subprocess.Process, job: int | None, *, completed: bool) -> None:
    await _stop(process, job, completed=completed)
    if not completed:
        # A full pipe pauses asyncio's reader. Drain in bounded chunks after
        # stopping the worker so the transport can reach EOF and release it.
        try:
            await asyncio.wait_for(asyncio.gather(_discard(process.stdout), _discard(process.stderr)), 1)
        except TimeoutError:
            pass  # A surviving writer must not block cancellation indefinitely.


async def _stop(process: asyncio.subprocess.Process, job: int | None, *, completed: bool) -> None:
    if job is not None:
        try:
            if completed or _kernel.TerminateJobObject(job, 1):
                return
        finally:
            _kernel.CloseHandle(job)

    # Some hosts forbid nested jobs. Fall back only while the launcher is alive.
    if process.returncode is not None:
        return
    root = os.environ.get('SystemRoot')
    if root:
        tool = Path(root) / 'System32' / 'taskkill.exe'
        try:
            await asyncio.to_thread(subprocess.run, [str(tool), '/PID', str(process.pid), '/T', '/F'],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    timeout=3, creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            pass
    if process.returncode is None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
