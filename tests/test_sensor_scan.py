import sys
from contextlib import nullcontext
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from web_server import App
from history_tools import HistoryConflict
from hobo_u30 import HoboProtocolError
from u30_settings import stop_for_scan
from test_history_tools import http_app


def snapshot(keys=('PAR',), deployed=('PAR',), code=0):
    return {'serial': '22005319', 'name': 'Test', 'observed_utc': datetime.now(timezone.utc).isoformat(),
            'logging': code == 1, 'status_code': code,
            'archive': {'serial': '22005319', 'name': 'Test', 'deployment': 23,
                        'launched_utc': '2026-10-28T13:00:00+00:00', 'wrap_enabled': True,
                        'logging_interval_seconds': 10, 'sampling_interval_seconds': 0,
                        'pointer_valid': True, 'metadata_valid': True,
                        'channels': [{'key': key} for key in deployed]},
            'sensors': [{'key': key, 'quality': 'ok', 'measurement': key,
                         'raw': 1, 'value': 2, 'serial': key} for key in keys]}


def fresh(app, data):
    app.state.update(snapshot=data, usb_connected=True, last_success_utc=data['observed_utc'])

def test_scan_and_scheduled_read_ignore_old_enrollment_policy(tmp_path):
    app = App(tmp_path, 10)
    with app.store.connect() as db:
        db.execute("INSERT OR REPLACE INTO state VALUES ('native_control', ?)", (json.dumps(dict(enabled=True)),))
    app = App(tmp_path, 10)
    app.reader.read = Mock(side_effect=lambda: snapshot(keys=('PAR', 'RH')))
    with patch('web_server.stop_for_scan') as stop, patch('web_server.apply_deployment') as deploy:
        ticket = app.request('refresh')
        assert app.status()['refresh']['pending']
        assert not app.request('sync')
        assert not app.request('refresh')
        assert app.run_device_cycle()
        state = app.status()
        assert state['refresh']['id'] == ticket
        assert state['refresh']['success'] and not state['refresh']['pending']
        assert state['pi_rows_written'] == 2
        for _ in range(3):
            app.poll_once()
            assert not app.device_busy()
        stop.assert_not_called()
        deploy.assert_not_called()
    with app.store.connect() as db:
        assert db.execute("SELECT COUNT(DISTINCT channel) FROM samples WHERE source='live'").fetchone()[0] == 2


@pytest.mark.parametrize('code', [1, 3, 5])
def test_stop_then_scan_works_with_invalid_memory_and_never_relaunches(tmp_path, code):
    app = App(tmp_path, 60)
    running = snapshot(code=code)
    running['archive']['pointer_valid'] = False
    fresh(app, running)
    stopped = snapshot(keys=('PAR', 'RH'))
    stopped['archive']['pointer_valid'] = False
    app.reader.read = Mock(return_value=stopped)
    ticket = app.request('refresh', stop_serial=running['serial'])
    with patch('web_server.stop_for_scan') as stop, patch('web_server.apply_deployment') as deploy:
        assert app.run_device_cycle()
        stop.assert_called_once_with(running['serial'])
        deploy.assert_not_called()
    state = app.status()
    assert state['refresh']['success'] and state['refresh']['id'] == ticket
    assert state['pi_rows_written'] == 2 and state['usb_connected']


def test_failed_stop_keeps_pi_recording_and_is_not_retried(tmp_path):
    app = App(tmp_path, 10)
    running = snapshot(code=1)
    fresh(app, running)
    app.reader.read = Mock(side_effect=lambda: snapshot(code=1))
    app.request('refresh', stop_serial=running['serial'])
    with patch('web_server.stop_for_scan', side_effect=OSError('stop failed')) as stop:
        assert app.run_device_cycle()
        state = app.status()
        assert not state['refresh']['success'] and not app.device_busy()
        assert state['usb_connected'] and state['pi_rows_written'] == 1
        app.poll_once()
        stop.assert_called_once()


def test_scan_failure_clears_last_write_count_and_releases_worker(tmp_path):
    app = App(tmp_path, 60)
    app.reader.read = Mock(side_effect=[snapshot(), OSError('USB lost')])
    app.poll_once()
    assert app.status()['pi_rows_written'] == 1
    app.request('refresh')
    assert app.run_device_cycle()
    state = app.status()
    assert not state['refresh']['success'] and not app.device_busy()
    assert state['pi_rows_written'] == 0 and not state['usb_connected']


def test_authenticated_scan_checks_password_origin_confirmation_and_serial(http_app):
    app, request = http_app
    fresh(app, snapshot(code=1))
    body = {'serial': '22005319', 'confirmed': True}
    assert request('/api/refresh', body)[0] == 403
    body['setup_key'] = 'test-only-key'
    assert request('/api/refresh', body, origin='http://evil.invalid')[0] == 403
    assert request('/api/refresh', {**body, 'confirmed': False})[0] == 400
    assert request('/api/refresh', {**body, 'serial': 'OTHER'})[0] == 409
    assert request('/api/u30/control', {**body, 'action': 'policy', 'enabled': True})[0] == 400
    assert not app.device_busy()
    code, reply = request('/api/refresh', body)
    assert code == 202 and reply['id'] == app.status()['refresh']['id']
    assert request('/api/refresh', body)[0] == 409


def test_stop_refuses_stale_or_already_stopped_device(tmp_path):
    app = App(tmp_path, 10)
    fresh(app, snapshot())
    with pytest.raises(HistoryConflict):
        app.request('refresh', stop_serial='22005319')
    fresh(app, snapshot(code=1))
    app.state['last_success_utc'] = '2000-01-01T00:00:00+00:00'
    with pytest.raises(HistoryConflict):
        app.request('refresh', stop_serial='22005319')


@pytest.mark.parametrize('serial, status', [(22005319, b'\x01'), (123, b'\x01'), (22005319, b'\x00'), (22005319, b'')])
def test_stop_rechecks_usb_identity_and_status_without_memory(serial, status):
    client = Mock(host_address=123)
    system = bytearray(29)
    system[13:17] = serial.to_bytes(4, 'big')
    client.transport.transact.return_value.payload = bytes(system)
    client._oser.return_value.payload = status
    with patch('u30_settings.writer_session', return_value=nullcontext(client)):
        if serial == 22005319 and status == b'\x01':
            stop_for_scan('22005319')
            client.stop_logging.assert_called_once()
            client._oser.assert_called_once_with(0x4F)
        else:
            with pytest.raises(HoboProtocolError):
                stop_for_scan('22005319')
            client.stop_logging.assert_not_called()
    client.command.assert_not_called()
