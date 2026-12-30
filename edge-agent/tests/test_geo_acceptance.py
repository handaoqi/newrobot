from copy import deepcopy
import json
from unittest.mock import Mock

from roamerx_edge.geo_acceptance import AcceptanceObservation, audit_checks, load_attempts, save_report
from .test_cellular_inertial import NOW, Store, make_resolver, network


def attempt(when, reason='initial', previous=None, status='valid', **extra):
    return {'lookup_at': when, 'reason': reason, 'status': status, 'previous_lookup_at': previous,
            'previous_status': 'valid', 'minimum_interval_seconds': 600, 'daily_interval_seconds': 86400, **extra}


def snapshot(when, cell=1):
    return {'sampled_at': when, 'sources': {'cellular': {'cell_identity': ['nr', 460, 1, 10, cell]}}}


def test_resolver_audits_only_real_requests_and_keeps_secrets_out_of_persisted_records(monkeypatch):
    store = Store()
    client, session, clock = make_resolver(monkeypatch, store)

    def actual_request(*args, **kwargs):
        assert store.values['geo_location.cellular.v2']['audit'][-1]['status'] == 'in_flight'
        return Mock(status_code=200, json=lambda: {'location': {'lat': 39.9, 'lng': 116.3}, 'accuracy': 100})

    session.post.side_effect = actual_request
    client.resolve(network(NOW), NOW)
    clock.return_value = 200
    client.resolve(network(NOW+100), NOW+100)
    assert len(client.audit) == 1
    assert client.audit[0]['reason'] == 'initial'
    assert client.audit[0]['status'] == 'valid'
    restored, session2, clock2 = make_resolver(monkeypatch, store)
    restored.resolve(network(NOW+200), NOW+200)
    session2.post.assert_not_called()
    assert len(restored.audit) == 1
    clock2.return_value = 90000
    restored.resolve(network(NOW+86400), NOW+86400)
    assert restored.audit[-1]['reason'] == 'same_cell_daily'
    assert audit_checks(restored.audit)['daily_refreshes_verified'] == 1
    assert 'test-private-key' not in json.dumps(store.values)


def test_manual_and_failed_network_retries_do_not_become_early_daily_refreshes():
    rows = [attempt(NOW), attempt(NOW+600, 'manual', NOW, status='network_error'),
            attempt(NOW+1200, 'same_cell_daily', NOW+600, previous_status='network_error')]
    assert audit_checks(rows)['violations'] == []
    assert audit_checks([attempt(NOW), attempt(NOW+599, 'manual', NOW)])['violations'][0]['code'] == 'global_interval'
    assert audit_checks([attempt(NOW), attempt(NOW+600, 'same_cell_daily', NOW)])['violations'][0]['code'] == 'same_cell_early'


def test_handover_latency_checks_first_attempt_and_does_not_accuse_network_retries():
    rows = [attempt(NOW+500, 'cell_changed', pending_since=NOW, status='network_error'),
            attempt(NOW+1100, 'cell_changed', pending_since=NOW)]
    assert audit_checks(rows)['violations'] == []
    assert audit_checks(rows)['handover_refreshes_verified'] == 0
    assert audit_checks([attempt(NOW+601, 'cell_changed', pending_since=NOW)])['violations'][0]['code'] == 'handover_late'


def test_full_day_requires_actual_continuous_samples_and_real_audited_refresh():
    observation = AcceptanceObservation(NOW, 86400)
    rows = [attempt(NOW+86400, 'same_cell_daily', NOW)]
    for elapsed in range(0, 86401, 10):
        result = observation.observe(snapshot(NOW+elapsed), rows if elapsed == 86400 else [], NOW+elapsed)
    assert result['checks']['continuous_day_verified'] is True
    assert result['checks']['daily_refreshes_verified'] == 1
    assert result['status'] == 'incomplete'
    missing = AcceptanceObservation(NOW, 86400)
    missing.observe({}, [], NOW)
    result = missing.observe(snapshot(NOW+86400), rows, NOW+86400)
    assert result['checks']['continuous_day_verified'] is False


def test_restart_preserves_observation_deadline_and_only_counts_cell_changes_once():
    first = AcceptanceObservation(NOW)
    first.observe(snapshot(NOW), [], NOW)
    saved = deepcopy(first.observe(snapshot(NOW+10, cell=2), [], NOW+10))
    resumed = AcceptanceObservation(NOW+20, saved=saved)
    report = resumed.observe(snapshot(NOW+20, cell=2), [], NOW+20)
    assert report['started_at'] == NOW
    assert report['deadline'] == NOW+90000
    assert report['observed_cell_changes'] == 1
    resumed.observe(snapshot(NOW+15), [], NOW+15)
    assert resumed.data['clock_discontinuity'] is True


def test_sampling_recovers_a_continuous_day_after_an_initial_gap():
    observation = AcceptanceObservation(NOW)
    observation.observe(snapshot(NOW), [], NOW)
    observation.observe({}, [], NOW+50)
    report = observation.observe(snapshot(NOW+60), [], NOW+60)
    assert report['continuous_since'] == NOW+60
    assert report['checks']['continuous_day_verified'] is False
    resumed = AcceptanceObservation(NOW+70, saved=deepcopy(report))
    for elapsed in range(70, 86461, 10):
        report = resumed.observe(snapshot(NOW+elapsed), [], NOW+elapsed)
    assert report['checks']['continuous_day_verified'] is True
    assert report['max_gap_seconds'] == 60
    assert report['deadline'] == NOW+90000


def test_reader_is_read_only_and_report_uses_a_private_atomic_file(tmp_path):
    import sqlite3
    database = tmp_path/'edge.db'
    with sqlite3.connect(database) as connection:
        connection.execute('CREATE TABLE agent_metadata(key TEXT PRIMARY KEY,value TEXT)')
        connection.execute('INSERT INTO agent_metadata VALUES(?,?)', ('geo_location.cellular.v2', json.dumps({'audit': [attempt(NOW)]})))
    assert load_attempts(database) == [attempt(NOW)]
    report = tmp_path/'report.json'
    save_report(report, {'checks': audit_checks(load_attempts(database))})
    assert report.stat().st_mode & 0o777 == 0o600
    assert json.loads(report.read_text())['checks']['attempts_observed'] == 1
