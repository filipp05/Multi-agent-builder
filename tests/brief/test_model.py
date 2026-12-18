import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from app.brief.model import CodexModel, ModelError, ModelRequest, run_process, safe_environment


def request():
    return ModelRequest(instruction='extract', data={}, schema={'type': 'object', 'properties': {'ok': {'type': 'boolean'}}, 'required': ['ok'], 'additionalProperties': False}, timeout_s=2)


def assert_stopped(pidfile):
    pid = int(pidfile.read_text())
    if os.name != 'nt':
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        return
    # os.kill(pid, 0) terminates the process on Windows. Only request synchronization.
    import _winapi
    try:
        handle = _winapi.OpenProcess(0x00100000, False, pid)
    except OSError as exc:
        assert exc.winerror == 87  # no process with this ID
    else:
        try:
            assert _winapi.WaitForSingleObject(handle, 1000) == _winapi.WAIT_OBJECT_0
        finally:
            _winapi.CloseHandle(handle)


@pytest.mark.asyncio
async def test_timeout_terminates_process(tmp_path):
    pidfile = tmp_path / 'pid'
    code = f'import os,time;open({str(pidfile)!r},"w").write(str(os.getpid()));time.sleep(20)'
    with pytest.raises(ModelError, match='timeout'):
        await run_process([sys.executable, '-c', code], timeout=.2)
    assert_stopped(pidfile)


@pytest.mark.asyncio
async def test_cancel_rejects_late_output(tmp_path):
    pidfile = tmp_path / 'pid'
    task = asyncio.create_task(run_process([sys.executable, '-c', f'import os,time;open({str(pidfile)!r},"w").write(str(os.getpid()));time.sleep(20)'], timeout=10))
    for _ in range(100):
        if pidfile.exists(): break
        await asyncio.sleep(.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError): await task
    assert_stopped(pidfile)


@pytest.mark.asyncio
async def test_output_limit():
    with pytest.raises(ModelError, match='output_limit'):
        await run_process([sys.executable, '-c', 'print("x"*10000)'], timeout=2, limit=100)


@pytest.mark.skipif(os.name != 'nt', reason='Windows job objects')
@pytest.mark.asyncio
@pytest.mark.parametrize('stream', ['stdout', 'stderr'])
async def test_overflow_releases_buffered_pipes(monkeypatch, stream):
    spawn = asyncio.create_subprocess_exec
    process = None

    async def capture(*args, **kwargs):
        nonlocal process
        process = await spawn(*args, **kwargs)
        return process

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', capture)
    code = f'import sys,time;sys.{stream}.buffer.write(b"x" * (2 * 1024 * 1024));time.sleep(5)'
    with pytest.raises(ModelError, match='output_limit'):
        await run_process([sys.executable, '-c', code], timeout=3)
    assert process.returncode is not None
    assert process.stdout.at_eof() and process.stderr.at_eof()


@pytest.mark.skipif(os.name != 'nt', reason='Windows job objects')
@pytest.mark.asyncio
@pytest.mark.parametrize('stop', ['cancel', 'timeout', 'output_limit'])
async def test_stops_child_when_taskkill_is_blocked(tmp_path, monkeypatch, stop):
    def blocked(*args, **kwargs):
        raise PermissionError('taskkill disabled')

    # Simulate the scheduling gap while asyncio is connecting the child's pipes.
    spawn = asyncio.create_subprocess_exec

    async def delayed_spawn(*args, **kwargs):
        process = await spawn(*args, **kwargs)
        await asyncio.sleep(.2)
        return process

    if stop == 'timeout':
        monkeypatch.setattr(asyncio, 'create_subprocess_exec', delayed_spawn)
    monkeypatch.setattr('subprocess.run', blocked)
    pidfile = tmp_path / 'worker'
    worker = (f'import os,time,pathlib;pathlib.Path({str(pidfile)!r}).write_text(str(os.getpid()));'
              'print("x"*1024, flush=True);time.sleep(8)')
    launcher = f'import subprocess,sys;subprocess.call([sys.executable, "-c", {worker!r}])'
    task = asyncio.create_task(run_process(
        [sys.executable, '-c', launcher], env=safe_environment(),
        timeout=1.5 if stop == 'timeout' else 5, limit=100 if stop == 'output_limit' else 4096,
    ))
    if stop == 'cancel':
        for _ in range(200):
            if pidfile.exists() and pidfile.stat().st_size:
                break
            await asyncio.sleep(.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(ModelError, match=stop):
            await task
    assert_stopped(pidfile)


@pytest.mark.skipif(os.name != 'nt', reason='Windows job objects')
@pytest.mark.asyncio
async def test_parallel_runs_have_separate_jobs(tmp_path):
    ready, finish = tmp_path / 'ready', tmp_path / 'finish'
    worker = f"""import pathlib, sys, time
pathlib.Path({str(ready)!r}).touch()
while not pathlib.Path({str(finish)!r}).exists():
    time.sleep(.01)
sys.stdout.buffer.write(sys.stdin.buffer.read())
"""
    other = asyncio.create_task(run_process(
        [sys.executable, '-c', worker], stdin=b'complete', timeout=6,
    ))
    try:
        for _ in range(200):
            if ready.exists():
                break
            await asyncio.sleep(.01)
        assert ready.exists()
        with pytest.raises(ModelError, match='output_limit'):
            await run_process([sys.executable, '-c', 'import time;print("overflow",flush=True);time.sleep(3)'],
                              limit=1, timeout=2)
    finally:
        finish.touch()
        result = await other
    assert result == (0, b'complete', b'')


@pytest.mark.asyncio
@pytest.mark.parametrize('error,expected', [('401 Unauthorized','auth'), ('usage limit reached','quota'), ('nonsense','execution')])
async def test_auth_and_quota_do_not_retry(error, expected):
    calls=[]
    async def runner(argv, **kw):
        calls.append(argv)
        if 'login' in argv: return 0, b'Logged in using ChatGPT', b''
        return 1, b'', error.encode()
    with pytest.raises(ModelError, match=expected):
        await CodexModel(runner=runner).generate(request())
    assert len([a for a in calls if 'exec' in a]) == 1


@pytest.mark.asyncio
async def test_bad_json_is_not_success():
    async def runner(argv, **kw):
        if 'login' in argv: return 0,b'Logged in using ChatGPT',b''
        return 0,b'{"type":"item.completed","item":{"type":"agent_message","text":"wrong"}}\n',b''
    with pytest.raises(ModelError, match='invalid_response'):
        await CodexModel(runner=runner).generate(request())


@pytest.mark.asyncio
async def test_no_api_fallback(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'test-never-forward')
    monkeypatch.setenv('OPENAI_BASE_URL', 'https://example.invalid')
    assert 'OPENAI_API_KEY' not in safe_environment()
    assert 'OPENAI_BASE_URL' not in safe_environment()
    calls=[]
    async def runner(argv, **kw):
        calls.append(argv)
        return 0,b'Logged in using an API key',b''
    with pytest.raises(ModelError, match='auth'):
        await CodexModel(runner=runner).generate(request())
    assert all('exec' not in a for a in calls)


@pytest.mark.asyncio
async def test_real_json_protocol_and_fixed_security_config():
    calls=[]
    async def runner(argv, **kw):
        calls.append(argv)
        if 'login' in argv: return 0,b'Logged in using ChatGPT',b''
        return 0, (json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'{"ok":true}'}})+'\n'+json.dumps({'type':'turn.completed','usage':{'input_tokens':1}})).encode(), b''
    result = await CodexModel(runner=runner).generate(request())
    assert result.data == {'ok': True}
    args=calls[-1]
    assert '--ignore-user-config' in args
    assert 'forced_login_method="chatgpt"' in args
    assert 'features.shell_tool=false' in args
    assert 'features.plugins=false' in args
    assert result.metadata['usage']['input_tokens'] == 1

@pytest.mark.asyncio
async def test_temporary_failure_records_all_attempts(monkeypatch):
    async def no_sleep(_): pass
    monkeypatch.setattr(asyncio,'sleep',no_sleep)
    count=0
    async def runner(argv,**kw):
        nonlocal count
        if 'login' in argv:return 0,b'Logged in using ChatGPT',b''
        count+=1
        if count<3:return 1,b'',b'503 Service Unavailable'
        return 0,b'{"type":"item.completed","item":{"type":"agent_message","text":"{\\"ok\\":true}"}}\n',b''
    result=await CodexModel(runner=runner).generate(request())
    assert len(result.metadata['attempts'])==3
    assert [x['error'] for x in result.metadata['attempts']]==['temporary','temporary',None]

def test_extraction_schema_rejects_unknown_field_paths():
    from app.brief.types import Extraction
    from jsonschema import Draft202012Validator
    schema=Extraction.model_json_schema()
    invalid={'candidates':[{'field_path':'calendar.deadline_date','value':'2026-12-01','input_id':'i','quote':'date'}], 'ambiguities':[], 'unsupported_requests':[]}
    assert list(Draft202012Validator(schema).iter_errors(invalid))
