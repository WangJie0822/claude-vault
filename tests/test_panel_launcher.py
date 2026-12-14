"""应用内启动：临时 HOME、真实回环服务，无模型或系统浏览器。"""
import http.client
import importlib
import importlib.util
import json
import io
from pathlib import Path
import threading
import time
from urllib.parse import urljoin, urlsplit
import webbrowser
from concurrent.futures import ThreadPoolExecutor

import pytest

from context_vault import control, panel_server
from context_vault.session_source import resolve_current_session


@pytest.fixture
def identity(tmp_path, monkeypatch):
    for key in ('HOME', 'USERPROFILE'):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / '.codex'))
    for sid in ('panel-a', 'panel-b'):
        path = tmp_path / '.codex/sessions' / ('rollout-' + sid + '.jsonl')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'type': 'session_meta', 'payload': {
            'id': sid, 'source': 'vscode', 'originator': 'Codex Desktop', 'cwd': str(tmp_path)}}) + '\n', encoding='utf-8')
    return tmp_path, resolve_current_session(host='codex', context={'thread_id': 'panel-a'}, home=tmp_path)


def get(port, path, headers=None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    conn.request('GET', path, headers=headers or {})
    response = conn.getresponse()
    result = response.status, dict(response.getheaders()), response.read()
    conn.close()
    return result


def test_originator_comes_from_verified_first_metadata(identity):
    home, ref = identity
    assert getattr(ref, 'originator', '') == 'Codex Desktop'
    with ref.transcript_path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps({'type': 'session_meta', 'payload': {'id': 'panel-a', 'originator': 'other'}}) + '\n')
    assert resolve_current_session(host='codex', context={'thread_id': 'panel-a'}, home=home).originator == 'Codex Desktop'


def test_concurrent_threads_share_port_and_keep_independent_controls(identity, monkeypatch):
    from context_vault import panel_launcher

    home, first = identity
    second = resolve_current_session(host='codex', context={'thread_id': 'panel-b'}, home=home)
    children = []
    popen = panel_launcher.subprocess.Popen

    def record(*args, **kwargs):
        child = popen(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(panel_launcher.subprocess, 'Popen', record)
    start = threading.Barrier(2)

    def prepare(ref):
        start.wait(timeout=5)
        return urlsplit(panel_launcher.prepare_panel(ref, home)['url'])

    def api(ref, cap, action, payload=None, *, expected_status=200, header_thread=None,
            allow_early_disconnect=False):
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        try:
            headers = {'Authorization': 'Bearer ' + cap, 'X-Context-Vault-Thread': header_thread or ref.thread_id,
                       'Origin': f'http://127.0.0.1:{port}', 'Content-Type': 'application/json'}
            conn.request('GET' if action == 'state' else 'POST', f'/sessions/{ref.thread_id}/api/{action}',
                         None if payload is None else json.dumps(payload), headers)
            response = conn.getresponse()
            data = response.read()
            assert response.status == expected_status
            return json.loads(data)
        except (ConnectionResetError, http.client.RemoteDisconnected):
            # Windows 在服务端提前拒绝且请求体还未读完时会重置连接。
            if not allow_early_disconnect:
                raise
        finally:
            conn.close()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.map(prepare, (first, second))
        assert a.port == b.port, 'concurrent prepare must share a listener'
        port = a.port
        caps = []
        for ref, url in ((first, a), (second, b)):
            status, headers, _ = get(port, url.path)
            assert status == 303
            destination = urlsplit(urljoin(url.geturl(), headers['Location']))
            assert destination.path == f'/sessions/{ref.thread_id}/'
            caps.append(destination.fragment)
            assert get(port, url.path)[0] == 410
        cap_a, cap_b = caps
        assert cap_a and cap_b and cap_a != cap_b
        op = {'epoch': 0, 'operation_id': 'first-setting', 'settings': {'fine_max_notes': 1}}
        for action, payload in (('state', None), ('ops', op), ('close', {})):
            api(second, cap_a, action, expected_status=401)
            api(second, cap_b, action, header_thread=first.thread_id, expected_status=403)
            if payload is not None:
                api(second, cap_a, action, payload, expected_status=401, allow_early_disconnect=True)
                api(second, cap_b, action, payload, header_thread=first.thread_id,
                    expected_status=403, allow_early_disconnect=True)
        assert api(first, cap_a, 'ops', op)['queued_revision'] == 1
        assert api(first, cap_a, 'state')['queued_revision'] == 1
        assert api(second, cap_b, 'state')['queued_revision'] == 0
        # 同线程的并发重开在同一实例内串行登记；只有最新的启动票据可用。
        with ThreadPoolExecutor(max_workers=2) as pool:
            repeated = list(pool.map(prepare, (first, first)))
        assert all(url.port == port for url in repeated)
        exchanges = [get(port, url.path) for url in repeated]
        assert sorted(status for status, _, _ in exchanges) == [303, 410]
        api(first, cap_a, 'state', expected_status=401)
        cap_a = next(urlsplit(headers['Location']).fragment for status, headers, _ in exchanges if status == 303)
        assert api(first, cap_a, 'state')['queued_revision'] == 1
        api(first, cap_a, 'close', {})
        assert api(second, cap_b, 'state')['thread_id'] == second.thread_id
        assert api(second, cap_b, 'ops', op)['queued_revision'] == 1
        api(second, cap_b, 'close', {})
        assert len(children) == 1
        assert children[0].wait(timeout=8) == 0
        # 旧实例已正常退出，下一次打开从同一用户目录恢复服务。
        reopened = urlsplit(panel_launcher.prepare_panel(first, home)['url'])
        assert get(reopened.port, reopened.path)[0] == 303
        assert len(children) == 2
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)


def test_registration_retry_and_second_codex_home(identity, monkeypatch):
    from context_vault import panel_launcher

    home, first = identity
    children = []
    popen = panel_launcher.subprocess.Popen

    def record(*args, **kwargs):
        child = popen(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(panel_launcher.subprocess, 'Popen', record)
    try:
        original = urlsplit(panel_launcher.prepare_panel(first, home)['url'])
        # 第一个监听器启动后才创建第二个根，使其无法通过继承的环境找到第二个线程。
        other = home / 'another-codex'
        source = other / 'sessions/rollout-panel-b.jsonl'
        source.parent.mkdir(parents=True)
        (home / '.codex/sessions/rollout-panel-b.jsonl').rename(source)
        monkeypatch.setenv('CODEX_HOME', str(other))
        second = resolve_current_session(host='codex', context={'thread_id': 'panel-b', 'codex_home': other}, home=home)
        getresponse = http.client.HTTPConnection.getresponse
        digests = []

        def lose_first_reply(conn):
            response = getresponse(conn)
            assert response.status == 200
            # 登记实际已完成。用持久化授权摘要判别重试是否错误地又轮换了一次。
            state = json.loads(control._ref_path(second, home).read_text(encoding='utf-8'))
            digests.append(state['attachment']['digest'])
            if len(digests) == 1:
                response.read()
                response.close()
                raise http.client.RemoteDisconnected()
            return response

        with monkeypatch.context() as patch:
            patch.setattr(http.client.HTTPConnection, 'getresponse', lose_first_reply)
            retried = urlsplit(panel_launcher.prepare_panel(second, home)['url'])
        assert original.port == retried.port
        assert len(digests) == 2 and digests[0] == digests[1]
        assert get(retried.port, retried.path)[0] == 303
        assert get(original.port, original.path)[0] == 303
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)


def test_ticket_exchange_is_single_use_and_not_anonymous_authorization(identity):
    home, ref = identity
    cap = control.attach(ref, home=home)['capability']
    server = panel_server.create_server(capability=cap, thread_id=ref.thread_id, home=home,
                                       launch_ticket='synthetic-launch-ticket')
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        port = server.server_port
        assert get(port, '/api/state')[0] == 401
        assert get(port, '/open/synthetic-launch-ticket', {'Origin': 'https://foreign.invalid'})[0] == 403
        status, headers, body = get(port, '/open/synthetic-launch-ticket')
        assert status == 303 and headers['Location'] == '/#' + cap and body == b''
        assert headers['Cache-Control'] == 'no-store' and headers['Referrer-Policy'] == 'no-referrer'
        assert get(port, '/open/synthetic-launch-ticket')[0] == 410
        assert get(port, '/api/state')[0] == 401
        assert get(port, '/api/state', {'Authorization': 'Bearer ' + cap, 'X-Context-Vault-Thread': 'panel-b'})[0] == 403
        assert get(port, '/api/state', {'Authorization': 'Bearer ' + cap, 'X-Context-Vault-Thread': 'panel-a'})[0] == 200
        for path in ('/', '/panel.js', '/health'):
            assert cap.encode() not in get(port, path)[2]
        state = control.local_state(ref, home=home)
        assert 'synthetic-launch-ticket' not in json.dumps(state)
        assert cap not in json.dumps(state)
    finally:
        server.shutdown(); server.server_close(); worker.join(timeout=5)


def test_only_one_concurrent_request_can_consume_ticket(identity):
    home, ref = identity
    cap = control.attach(ref, home=home)['capability']
    server = panel_server.create_server(capability=cap, thread_id=ref.thread_id, home=home, launch_ticket='race')
    worker = threading.Thread(target=server.serve_forever, daemon=True); worker.start()
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            calls = [pool.submit(get, server.server_port, '/open/race') for _ in range(4)]
            statuses = [call.result(timeout=10)[0] for call in calls]
        assert sorted(statuses) == [303, 410, 410, 410]
    finally:
        server.shutdown(); server.server_close(); worker.join(timeout=5)


def test_expired_ticket_does_not_grant_access(identity):
    home, ref = identity
    cap = control.attach(ref, home=home)['capability']
    server = panel_server.create_server(capability=cap, thread_id=ref.thread_id, home=home, launch_ticket='expired')
    server.ticket_deadline = time.monotonic() - 1
    worker = threading.Thread(target=server.serve_forever, daemon=True); worker.start()
    try:
        assert get(server.server_port, '/open/expired')[0] == 410
    finally:
        server.shutdown(); server.server_close(); worker.join(timeout=5)


def test_prepare_launches_real_child_without_exposing_capability(identity, monkeypatch):
    home, ref = identity
    assert importlib.util.find_spec('context_vault.panel_launcher') is not None, 'missing in-app launcher'
    launcher = importlib.import_module('context_vault.panel_launcher')
    children = []
    commands = []
    original = launcher.subprocess.Popen
    def record(*args, **kwargs):
        commands.append(args[0])
        child = original(*args, **kwargs)
        children.append(child)
        return child
    monkeypatch.setattr(launcher.subprocess, 'Popen', record)
    monkeypatch.setattr(webbrowser, 'open', lambda *_: pytest.fail('must not open system browser'))
    result = launcher.prepare_panel(ref, home)
    parsed = urlsplit(result['url'])
    cap = None
    try:
        assert result['status'] == 'prepared' and result['thread_id'] == ref.thread_id
        assert parsed.hostname == '127.0.0.1' and parsed.path.startswith('/sessions/panel-a/open/')
        assert not parsed.query and not parsed.fragment
        status, headers, _ = get(parsed.port, parsed.path)
        assert status == 303
        cap = headers['Location'].split('#', 1)[1]
        assert cap not in json.dumps(result)
        assert cap not in json.dumps(commands)
        state = control.local_state(ref, home=home)
        assert state['panel_base_url'] == 'http://127.0.0.1:' + str(parsed.port) + '/sessions/panel-a/'
        saved = ''.join(p.read_text(encoding='utf-8') for p in (home / '.context-vault').rglob('*.json'))
        assert cap not in saved and parsed.path.rsplit('/', 1)[1] not in saved
    finally:
        if cap:
            conn = http.client.HTTPConnection('127.0.0.1', parsed.port, timeout=5)
            conn.request('POST', '/sessions/panel-a/api/close', '{}', {'Authorization': 'Bearer ' + cap,
                'X-Context-Vault-Thread': ref.thread_id, 'Origin': 'http://127.0.0.1:' + str(parsed.port),
                'Content-Type': 'application/json'})
            conn.getresponse().read(); conn.close()
        for child in children:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)


def test_prepare_failure_is_sanitized_and_detaches(identity, monkeypatch):
    home, ref = identity
    launcher = importlib.import_module('context_vault.panel_launcher')
    def fail(*args, **kwargs):
        raise OSError('synthetic-secret-must-not-leak')
    monkeypatch.setattr(launcher.subprocess, 'Popen', fail)
    with pytest.raises(ValueError, match='^panel preparation failed$'):
        launcher.prepare_panel(ref, home)
    state_path = control._ref_path(ref, home)
    if state_path.exists():
        assert json.loads(state_path.read_text(encoding='utf-8')).get('attachment', {}).get('lease_until', 0) == 0


@pytest.mark.parametrize('failure', ['terminate', 'wait'])
def test_cleanup_failure_cannot_keep_attachment_or_replace_public_error(identity, monkeypatch, failure):
    home, ref = identity
    launcher = importlib.import_module('context_vault.panel_launcher')
    class Child:
        stdin = io.BytesIO()
        stdout = io.BytesIO(b'not-json')
        killed = False
        def poll(self): return None
        def terminate(self):
            if failure == 'terminate': raise OSError('termination denied')
        def wait(self, timeout):
            raise launcher.subprocess.TimeoutExpired('child', timeout)
        def kill(self): self.killed = True
    child = Child()
    monkeypatch.setattr(launcher.subprocess, 'Popen', lambda *a, **k: child)
    with pytest.raises(ValueError, match='^panel preparation failed$'):
        launcher.prepare_panel(ref, home)
    state_path = control._ref_path(ref, home)
    if state_path.exists():
        assert json.loads(state_path.read_text(encoding='utf-8')).get('attachment', {}).get('lease_until', 0) == 0
    assert child.stdout.closed and child.killed


def test_unresponsive_reader_is_not_closed_under_its_buffer_lock(identity, monkeypatch):
    home, ref = identity
    launcher = importlib.import_module('context_vault.panel_launcher')
    release, finished = threading.Event(), threading.Event()
    class Reader:
        closed = False
        def readline(self, size):
            try:
                release.wait(3)
                return b''
            finally: finished.set()
        def close(self):
            assert finished.is_set(), 'closing a buffer with an active reader can wait without a bound'
            self.closed = True
    class Child:
        stdin = io.BytesIO()
        stdout = Reader()
        def poll(self): return None
        def terminate(self): raise OSError('synthetic termination denied')
        def kill(self): raise OSError('synthetic kill denied')
    child = Child()
    monkeypatch.setattr(launcher.subprocess, 'Popen', lambda *a, **k: child)
    monkeypatch.setattr(launcher, 'READY_TIMEOUT', 0.01)
    try:
        with pytest.raises(ValueError, match='^panel preparation failed$'):
            launcher.prepare_panel(ref, home)
        assert child.stdout.closed is False
    finally:
        release.set()
        assert finished.wait(1)

@pytest.mark.parametrize("failure, reuse", [
    ("discovery", False), ("base", False), ("base", True),
])
def test_registration_is_revoked_on_metadata_failure(identity, monkeypatch, failure, reuse):
    from context_vault import panel_launcher

    home, ref = identity
    other = resolve_current_session(host="codex", context={"thread_id": "panel-b"}, home=home)
    children = []
    start = panel_launcher._start

    def start_child(home):
        instance, proc = start(home)
        children.append(proc)
        return instance, proc

    def reject_write(*args, **kwargs):
        raise OSError("simulated metadata failure")

    monkeypatch.setattr(panel_launcher, "_start", start_child)
    try:
        if reuse:
            prior = urlsplit(panel_launcher.prepare_panel(other, home)["url"])
        target, attr = ((panel_launcher, "atomic_write_json") if failure == "discovery"
                        else (control, "set_panel_base_url"))
        monkeypatch.setattr(target, attr, reject_write)
        with pytest.raises(ValueError, match="^panel preparation failed$"):
            panel_launcher.prepare_panel(ref, home)
        saved = json.loads(control._ref_path(ref, home).read_text(encoding="utf-8"))
        assert saved["attachment"]["lease_until"] == 0
        assert len(children) == 1
        if reuse:
            status, headers, _ = get(prior.port, prior.path)
            assert status == 303
            capability = headers["Location"].split("#", 1)[1]
            status, _, body = get(prior.port, "/sessions/panel-b/api/state", {
                "Authorization": "Bearer " + capability, "X-Context-Vault-Thread": "panel-b"})
            assert status == 200 and json.loads(body)["thread_id"] == "panel-b"
        else:
            assert children[0].poll() is not None
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)
