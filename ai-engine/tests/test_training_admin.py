import io
import pytest
import api.app as api
from runtime.training_process import TrainingProcess

@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(api, 'training_state', {**api.training_state, 'is_training': False, 'run_id': None})
    monkeypatch.setattr(api, 'run_store', api.RunStore(tmp_path / 'runs'))
    monkeypatch.setattr(api, 'RESOURCE_LOCK', tmp_path / 'engine.lock')
    monkeypatch.setattr(api, 'training_process', TrainingProcess())
    monkeypatch.setattr(api, 'emit_training_status', lambda: None)
    monkeypatch.setitem(api.app.config, 'ADMIN_ACCESS_TOKEN', 't' * 48)
    client = api.app.test_client()
    assert client.post('/api/admin/session', json={'token': 't' * 48}).status_code == 200
    return client

@pytest.mark.parametrize('payload', [[], {'strategy': []}, {'strategy': 'unknown'}, {'epochs': True}, {'epochs': 0}, {'max_moves': -1}, {'white_strategy': 'random'}, {'fen_type': 'endgames'}])
def test_reject_invalid_requests(client, payload):
    response = client.post('/api/admin/training/start', json=payload)
    assert response.status_code == 400
    assert not api.training_state['is_training']


def test_mirror_command_and_exit_failure(client, monkeypatch, tmp_path):
    monkeypatch.setattr(api, "seed_training_candidate", lambda: tmp_path / "model.pth")
    calls = []
    class Process:
        stdout = io.StringIO('')
        returncode = 7
        def wait(self, **kwargs): return 7
    def launch(command, **kwargs):
        calls.append(command)
        return Process()
    monkeypatch.setattr(api.training_process, 'launch', launch)
    api.run_training('mirror_match', 2, 120, 'model', 'model', 'from_scratch')
    assert calls[0][calls[0].index('--max-plies') + 1] == '120'
    assert calls[0][calls[0].index('--epochs') + 1] == '2'
    assert 'code 7' in api.training_state['current_status']
    assert not api.training_state['is_training']


def test_cancellation_keeps_training_busy_until_worker_finishes(client, monkeypatch):
    api.training_state['is_training'] = True
    response = client.post('/api/admin/training/stop')
    assert response.status_code == 200
    assert api.training_state['is_training']
    assert api.training_process.stop_requested.is_set()
    assert client.post('/api/admin/training/start', json={}).status_code == 409
    monkeypatch.setattr(api, 'run_mirror_match_training', lambda *args: None)
    api.run_training('mirror_match', 1, 80, 'model', 'model', 'from_scratch')
    assert api.training_state['current_status'] == 'Training stopped by user'
    assert not api.training_state['is_training']


def test_csv_dataset_validation_and_history(client, monkeypatch, tmp_path):
    monkeypatch.setattr(api, 'ENGINE_ROOT', tmp_path)
    (tmp_path / 'positions.csv').write_text('FEN,Move,Result,GameId\n')
    assert client.get('/api/admin/training/datasets').get_json()['datasets'][0]['has_game_id']
    for name in ['../positions.csv', 'missing.csv', [], None]:
        assert client.post('/api/admin/training/start', json={'strategy': 'csv', 'dataset': name}).status_code == 400
    class InlineThread:
        def __init__(self, target, args): self.target, self.args = target, args
        def start(self): self.target(*self.args)
    monkeypatch.setattr(api.threading, 'Thread', InlineThread)
    monkeypatch.setattr(api, 'run_csv_training', lambda *args: None)
    response = client.post('/api/admin/training/start', json={'strategy': 'csv', 'dataset': 'positions.csv', 'epochs': 1, 'max_rows': 512})
    assert response.status_code == 200
    history = client.get('/api/admin/training/runs').get_json()['runs']
    assert len(history) == 1
    assert history[0]['status'] == 'completed'
    assert history[0]['config']['max_rows'] == 512
    assert api.RunStore(api.run_store.root).history()[0]['id'] == history[0]['id']


def test_csv_command_isolated_outputs_and_metrics(client, monkeypatch):
    import json
    record = api.run_store.create('csv', {})
    api.training_state.update(run_id=record['id'], metrics={})
    commands = []
    class Process:
        stdout = io.StringIO(json.dumps({'event': 'training_metrics', 'epoch': 1, 'phase': 'training', 'rows': 4, 'loss': .5, 'top1': 50}) + '\n')
        returncode = 0
        def wait(self, **kwargs): return 0
    def launch(command, **kwargs):
        commands.append(command)
        return Process()
    monkeypatch.setattr(api.training_process, 'launch', launch)
    api.run_csv_training(1, {'dataset': 'positions.csv', 'batch_size': 2, 'max_rows': 4})
    command = commands[0]
    assert '--json-metrics' in command
    assert str(api.run_store.root / record['id'] / 'model.pth') in command
    assert 'danibot.pth' not in command
    assert api.run_store.history()[0]['metrics']['rows'] == 4
    assert (api.run_store.root / record['id'] / 'output.log').exists()


def test_restart_does_not_claim_worker_completed(client):
    api.run_store.create('csv', {})
    record = client.get('/api/admin/training/runs').get_json()['runs'][0]
    assert record['status'] == 'unknown'
    assert 'cannot be recovered' in record['message']


def test_resume_requires_committed_checkpoint(client):
    record = api.run_store.create('csv', {})
    api.run_store.update(record['id'], status='stopped')
    response = client.post(f"/api/admin/training/runs/{record['id']}/resume")
    assert response.status_code == 409
    assert 'checkpoint' in response.get_json()['error']
    assert api.run_store.read(record['id'])['status'] == 'stopped'


def test_resume_preserves_original_config_and_run(client, monkeypatch, tmp_path):
    monkeypatch.setattr(api, 'ENGINE_ROOT', tmp_path)
    (tmp_path / 'data.csv').write_text('FEN,Move,Result,GameId\n')
    config = {'dataset': 'data.csv', 'epochs': 3, 'batch_size': 8, 'max_rows': 512,
              'max_moves': 80, 'white_strategy': 'model', 'black_strategy': 'model', 'fen_type': 'from_scratch'}
    record = api.run_store.create('csv', config)
    api.run_store.update(record['id'], status='stopped')
    (api.run_store.root / record['id'] / 'resume.pt').write_bytes(b'test checkpoint')
    calls = []
    class InlineThread:
        def __init__(self, target, args): self.target, self.args = target, args
        def start(self): self.target(*self.args)
    monkeypatch.setattr(api.threading, 'Thread', InlineThread)
    monkeypatch.setattr(api, 'run_csv_training', lambda epochs, options: calls.append((epochs, options)))
    response = client.post(f"/api/admin/training/runs/{record['id']}/resume", json={'epochs': 100, 'batch_size': 200})
    assert response.status_code == 200
    assert calls == [(3, {'dataset': 'data.csv', 'batch_size': 8, 'max_rows': 512, 'device': 'auto', 'resume': True})]
    history = api.run_store.history()
    assert len(history) == 1
    assert history[0]['id'] == record['id']
    assert history[0]['attempts'] == 2
    assert history[0]['config'] == config


@pytest.mark.parametrize('status', ['running', 'completed', 'unknown'])
def test_resume_rejects_unconfirmed_or_completed_run(client, status):
    record = api.run_store.create('csv', {})
    api.run_store.update(record['id'], status=status)
    assert client.post(f"/api/admin/training/runs/{record['id']}/resume").status_code == 409


def test_metrics_persist_without_duplicate_points(client):
    record = api.run_store.create('csv', {})
    point = {'phase': 'validation', 'epoch': 1, 'validation': {'rows': 5, 'loss': 2.0, 'top1': 40}}
    api.run_store.record_metrics(record['id'], point, point)
    updated = {**point, 'validation': {**point['validation'], 'loss': 1.5}}
    api.run_store.record_metrics(record['id'], updated, updated)
    response = client.get(f"/api/admin/training/runs/{record['id']}/metrics")
    assert response.get_json()['series'] == [updated]
    assert 'series' not in api.run_store.history()[0]
    assert api.RunStore(api.run_store.root).read(record['id'])['series'] == [updated]
    assert client.get('/api/admin/training/runs/not-an-id/metrics').status_code == 404


def test_model_api_rejects_running_or_unfinished_candidates(client, monkeypatch, tmp_path):
    from models.model_registry import ModelRegistry
    monkeypatch.setattr(api, 'model_registry', ModelRegistry(tmp_path))
    api.training_state['is_training'] = True
    assert client.post('/api/admin/models/promote', json={}).status_code == 409
    assert client.post('/api/admin/models/rollback').status_code == 409
    api.training_state['is_training'] = False
    record = api.run_store.create('csv', {})
    assert client.post('/api/admin/models/promote', json={'run_id': record['id'], 'variant': 'final'}).status_code == 409
    assert client.get('/api/admin/models').get_json()['active'] is None
    assert client.post('/api/admin/models/rollback').status_code == 400


def test_benchmark_validation_and_resource_lock(client, monkeypatch, tmp_path):
    monkeypatch.setattr(api, 'benchmark_state', {'running': False, 'id': None})
    monkeypatch.setattr(api, 'benchmark_store', api.RunStore(tmp_path / 'benchmarks'))
    for data in [[], {'pairs': 0}, {'max_plies': True}, {'variant': 'missing'}]:
        assert client.post('/api/admin/benchmarks/start', json=data).status_code == 400
    api.benchmark_state['running'] = True
    assert client.post('/api/admin/training/start', json={}).status_code == 409
    assert client.post('/api/admin/models/rollback').status_code == 409
    assert client.post('/api/admin/benchmarks/start', json={}).status_code == 409
    assert client.get('/api/admin/benchmarks/not-an-id/report').status_code == 404


def test_benchmark_worker_saves_summary(client, monkeypatch, tmp_path):
    import json
    from runtime.training_process import TrainingProcess
    monkeypatch.setattr(api, 'benchmark_store', api.RunStore(tmp_path / 'benchmarks'))
    monkeypatch.setattr(api, 'benchmark_process', TrainingProcess())
    monkeypatch.setattr(api, 'benchmark_state', {'running': True, 'id': None})
    record = api.benchmark_store.create('paired-policy-v1', {'candidate': {}, 'baseline': {}, 'pairs': 1, 'max_plies': 2})
    monkeypatch.setattr(api.model_registry, 'snapshot_path', lambda entry: tmp_path / 'weights.pth')
    class Process:
        returncode = 0
        def wait(self): return 0
    def launch(command, **kwargs):
        from pathlib import Path
        output = Path(command[command.index('--output') + 1])
        output.write_text(json.dumps({'summary': {'capped': 2, 'score': None}}))
        return Process()
    monkeypatch.setattr(api.benchmark_process, 'launch', launch)
    api.run_benchmark(record)
    saved = api.benchmark_store.read(record['id'])
    assert saved['status'] == 'completed'
    assert saved['metrics'] == {'capped': 2, 'score': None}
    assert not api.benchmark_state['running']


def test_history_recovers_completed_supervised_run(client):
    from runtime.job_supervisor import atomic_json
    import json
    record = api.run_store.create('csv', {'epochs': 1})
    directory = api.run_store.root / record['id']
    event = {'event': 'training_metrics', 'phase': 'validation', 'epoch': 1, 'validation': {'rows': 2, 'loss': .4, 'top1': 50}}
    (directory / 'process.log').write_text(json.dumps(event) + '\n')
    atomic_json(directory / 'process.json', {'state': 'completed', 'returncode': 0})
    response = client.get('/api/admin/training/runs')
    recovered = response.get_json()['runs'][0]
    assert recovered['status'] == 'completed'
    assert recovered['metrics']['validation']['loss'] == .4
    assert api.run_store.read(record['id'])['status'] == 'completed'
    assert api.run_store.read(record['id'])['series'] == [event]


def test_history_marks_lost_supervisor_interrupted(client):
    from runtime.job_supervisor import atomic_json
    record = api.run_store.create('csv', {'epochs': 1})
    atomic_json(api.run_store.root / record['id'] / 'process.json', {'state': 'running'})
    response = client.get('/api/admin/training/runs')
    assert response.get_json()['runs'][0]['status'] == 'interrupted'


def test_recovered_live_metrics_advance_and_stop(client, monkeypatch):
    import json
    from runtime.job_supervisor import atomic_json, lock_file
    record = api.run_store.create('csv', {'epochs': 4})
    directory = api.run_store.root / record['id']
    atomic_json(directory / 'process.json', {'state': 'running'})
    owner = lock_file(directory / 'process.lock')
    event = {'event': 'training_metrics', 'phase': 'training', 'epoch': 2, 'rows': 64, 'loss': .5, 'top1': 40}
    validation = {'event': 'training_metrics', 'phase': 'validation', 'epoch': 2, 'validation': {'loss': .4, 'top1': 50}}
    log = directory / 'process.log'
    try:
        log.write_text(json.dumps(event) + '\n' + json.dumps(validation)[:20])
        status = client.get('/api/admin/training/status').get_json()
        assert status['is_training'] and status['run_id'] == record['id']
        assert status['epochs'] == 1 and status['metrics']['rows'] == 64
        assert status['loss_value'] == .5 and status['accuracy'] == 40
        assert status['start_time'] == record['started_at']
        assert api.run_store.read(record['id'])['series'] == [event]
        emitted = {}
        monkeypatch.setattr(api, 'emit', lambda name, data: emitted.update({name: data}))
        with api.app.test_request_context():
            from flask import session
            import time
            session.update(admin=True, admin_issued=time.time())
            api.handle_connect()
        assert emitted['training_status']['run_id'] == record['id']
        assert emitted['training_status']['metrics']['rows'] == 64
        # Polling an unchanged log must not fsync the same metrics again.
        original_write = api.run_store.write
        monkeypatch.setattr(api.run_store, 'write', lambda _: pytest.fail('Unchanged metrics rewritten'))
        assert client.get('/api/admin/training/status').status_code == 200
        monkeypatch.setattr(api.run_store, 'write', original_write)
        log.write_text(json.dumps(event) + '\n' + json.dumps(validation) + '\n')
        status = client.get('/api/admin/training/status').get_json()
        assert status['epochs'] == 2 and status['metrics']['validation']['loss'] == .4
        assert client.post('/api/admin/training/stop').status_code == 200
        assert (directory / 'stop.request').exists()
    finally:
        owner.close()
    atomic_json(directory / 'process.json', {'state': 'stopped', 'returncode': -15})
    assert not client.get('/api/admin/training/status').get_json()['is_training']
    assert api.run_store.read(record['id'])['status'] == 'stopped'


def test_recovery_ignores_malformed_metric_events(client):
    import json
    from runtime.job_supervisor import atomic_json
    record = api.run_store.create('csv', {'epochs': 1})
    directory = api.run_store.root / record['id']
    invalid = [[], {'event': 'training_metrics'},
               {'event': 'training_metrics', 'epoch': True, 'phase': 'training'},
               {'event': 'training_metrics', 'epoch': 1, 'phase': 'training', 'rows': []},
               {'event': 'training_metrics', 'epoch': 1, 'phase': 'training', 'loss': float('nan')}]
    (directory / 'process.log').write_text('\n'.join(map(json.dumps, invalid)) + '\n')
    atomic_json(directory / 'process.json', {'state': 'completed', 'returncode': 0})
    response = client.get('/api/admin/training/runs')
    assert response.status_code == 200
    assert response.get_json()['runs'][0]['metrics'] == {}


def test_selfplay_candidate_is_isolated_from_active_model(client, monkeypatch, tmp_path):
    from types import SimpleNamespace
    source = tmp_path / 'active.pth'
    source.write_bytes(b'active weights')
    monkeypatch.setattr(api, 'model_registry', SimpleNamespace(active_path=lambda: source))
    run = api.run_store.create('mirror_match', {'epochs': 1})
    api.training_state['run_id'] = run['id']
    candidate = api.seed_training_candidate()
    assert candidate != source
    assert candidate.read_bytes() == source.read_bytes()
    candidate.write_bytes(b'candidate weights')
    assert source.read_bytes() == b'active weights'


@pytest.mark.parametrize('payload', [{'workers': -1}, {'workers': True}, {'workers': 129}, {'worker_threads': 0}, {'worker_threads': 1.5}])
def test_reject_invalid_mirror_resources(client, payload):
    assert client.post('/api/admin/training/start', json={'strategy': 'mirror_match', **payload}).status_code == 400


def test_mirror_resource_settings_reach_subprocess(client, monkeypatch, tmp_path):
    record = api.run_store.create('mirror_match', {'workers': 4, 'worker_threads': 2})
    api.training_state['run_id'] = record['id']
    monkeypatch.setattr(api, 'seed_training_candidate', lambda: tmp_path / 'model.pth')
    calls = []
    class Process:
        stdout = io.StringIO('')
        returncode = 0
        def wait(self, **kwargs): return 0
    def launch(command, **kwargs):
        calls.append(command)
        return Process()
    monkeypatch.setattr(api.training_process, 'launch', launch)
    api.run_mirror_match_training(1, 80, 'model', 'model', 'from_scratch')
    assert calls[0][calls[0].index('--workers') + 1] == '4'
    assert calls[0][calls[0].index('--worker-threads') + 1] == '2'


def test_position_history_survives_reload_and_skips_partial(client, monkeypatch, tmp_path):
    store = api.RunStore(tmp_path/'benchmarks')
    monkeypatch.setattr(api, 'benchmark_state', {'running': False, 'id': None})
    config = dict(model='miguelV2_best.pth', suite='quick', total=25, mode='model')
    for status, judge in [('completed', 'SF'), ('stopped', 'SF'), ('completed', 'other'), ('completed', 'SF')]:
        run = store.create('positions-v1', config)
        store.update(run['id'], status=status, metrics=dict(done=25, suiteHash='abc', judgeName=judge))
    monkeypatch.setattr(api, 'benchmark_store', api.RunStore(store.root))
    runs = client.get('/api/admin/benchmarks').json['runs']
    assert runs[0]['previous'] == runs[3]['id']
    assert all('previous' not in row for row in runs[1:])


@pytest.mark.parametrize('bad', [dict(depth=True), dict(judge=50), dict(model='../weights'),
                                 dict(simulations=-1), dict(suite=[]), dict(milliseconds=0)])
def test_bad_suite_settings(client, bad):
    request = dict(kind='positions-v1', mode='model', model='miguelV2_best.pth', suite='quick',
                   depth=5, milliseconds=500, simulations=96, judge=10)
    assert client.post('/api/admin/benchmarks/start', json={**request, **bad}).status_code == 400
