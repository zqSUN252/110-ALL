"""Cluster readiness must cover interrupted starts as well as normal startup."""
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from tools import dev_runtime

    clock = SimpleNamespace(seconds=0)

    def advance(seconds):
        clock.seconds += seconds

    monkeypatch.setattr(dev_runtime, 'time', SimpleNamespace(monotonic=lambda: clock.seconds, sleep=advance))
    return dev_runtime, clock


def test_wait_survives_a_long_recovery(runtime, monkeypatch, tmp_path):
    dev, clock = runtime
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=1 if clock.seconds < 62 else 0)

    monkeypatch.setattr(dev, 'subprocess', SimpleNamespace(run=run))
    dev.wait_for_cluster(tmp_path, 54321)
    assert clock.seconds >= 62
    assert calls[0][1:] == ['-h', '127.0.0.1', '-p', '54321']
    assert calls[-1][1:] == ['-D', str(tmp_path), 'status']


def test_recovery_timeout_is_bounded(runtime, monkeypatch, tmp_path):
    dev, clock = runtime
    monkeypatch.setattr(dev, 'subprocess', SimpleNamespace(run=lambda *a, **kw: SimpleNamespace(returncode=2)))
    with pytest.raises(RuntimeError, match='did not become ready'):
        dev.wait_for_cluster(tmp_path, 54321)
    assert clock.seconds == dev.STARTUP_TIMEOUT


def test_ready_port_is_not_an_owned_cluster(runtime, monkeypatch, tmp_path):
    dev, _ = runtime
    results = iter([0, 3])
    monkeypatch.setattr(dev, 'subprocess', SimpleNamespace(run=lambda *a, **kw: SimpleNamespace(returncode=next(results))))
    with pytest.raises(RuntimeError, match='owned cluster is not running'):
        dev.wait_for_cluster(tmp_path, 54321)
