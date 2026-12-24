"""Fake runners only: no OS keyring, D-Bus, or key value is read."""
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from dashboard.quotas import deepseek_worker as worker
from hooks import opencode_go_models
from integrations.hermes.telegram import settings as telegram_settings

ROOT = Path(__file__).resolve().parents[1]
REF = {'store': 'secret-service', 'attributes': {'service': 'fixture-service',
                                                'account': 'fixture-account'}}
CANARY = 'synthetic-secret-canary'


@pytest.fixture
def reader(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location('credential_reasons_reader',
                                                  ROOT / 'hooks/llm_secret_reader.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tool = tmp_path / 'secret-tool'
    tool.write_text('synthetic fixture, never run')
    tool.chmod(0o700)
    monkeypatch.setattr(module, 'SECRET_TOOL', str(tool))
    monkeypatch.setattr(module.sys, 'platform', 'linux')
    return module


def test_search_probe_splits_missing_locked_unlocked_and_unknown(reader):
    cases = [
        ('aoao 0 0\n', 0, 'missing'),
        ('aoao 0 1 "/locked/item"\n', 0, 'locked'),
        ('aoao 1 "/open/item" 0\n', 0, 'unlocked'),
        ('aoao 1 "/open" 1 "/locked"\n', 0, 'unlocked'),
        ('aoao 0 0\n', 1, 'unknown'),
        ('private noise\n', 0, 'unknown'),
    ]
    for output, returncode, expected in cases:
        def run(argv, **options):
            assert argv[-7:] == ['SearchItems', 'a{ss}', '2', 'account',
                                 'fixture-account', 'service', 'fixture-service']
            assert options['stdin'] == subprocess.DEVNULL
            return SimpleNamespace(returncode=returncode, stdout=output)
        assert reader.ref_state(REF, runner=run) == expected
        assert reader.ref_is_locked(REF, runner=run) is (expected == 'locked')


def test_missing_item_is_named_only_when_the_probe_confirms_it(reader):
    def lookup(argv, **options):
        return SimpleNamespace(returncode=1, stdout=b'')

    def probe(output, returncode=0):
        return lambda argv, **options: SimpleNamespace(returncode=returncode, stdout=output)

    with pytest.raises(ValueError) as error:
        reader.read_ref(REF, runner=lookup, probe_runner=probe('aoao 0 0\n'))
    assert str(error.value) == 'credential_item_missing'
    assert CANARY not in str(error.value)

    for output, returncode in [('aoao 0 1 "/locked/item"\n', 0),
                               ('aoao 1 "/open/item"\n', 0),
                               ('private noise\n', 0),
                               ('aoao 0 0\n', 1)]:
        with pytest.raises(ValueError) as error:
            reader.read_ref(REF, runner=lookup, probe_runner=probe(output, returncode))
        assert str(error.value) == 'credential_unavailable'

    def failed_probe(argv, **options):
        raise subprocess.TimeoutExpired(argv, 3)

    with pytest.raises(ValueError) as error:
        reader.read_ref(REF, runner=lookup, probe_runner=failed_probe)
    assert str(error.value) == 'credential_unavailable'


def test_failed_lookup_always_uses_the_value_free_probe(reader):
    calls = []

    def probe(argv, **options):
        calls.append(argv)
        assert argv[-7:] == ['SearchItems', 'a{ss}', '2', 'account',
                             'fixture-account', 'service', 'fixture-service']
        return SimpleNamespace(returncode=0, stdout='aoao 1 "/open/item" 0\n')

    with pytest.raises(ValueError) as error:
        reader.read_ref(REF, runner=lambda argv, **options: SimpleNamespace(returncode=1, stdout=b''),
                        probe_runner=probe)
    assert str(error.value) == 'credential_unavailable'
    assert len(calls) == 1


def test_default_collection_warning_uses_the_read_alias_method(reader):
    seen = []

    def root(argv, **options):
        seen.append(argv)
        assert argv[-7:] == ['call', 'org.freedesktop.secrets', '/org/freedesktop/secrets',
                             'org.freedesktop.Secret.Service', 'ReadAlias', 's', 'default']
        return SimpleNamespace(returncode=0, stdout='o "/"\n')

    stream = io.StringIO()
    assert reader.default_collection_missing(runner=root) is True
    assert reader.warn_default_collection(REF, item_state='missing', runner=root, stream=stream) is True
    warning = stream.getvalue()
    assert 'no default collection' in warning and 'ReadAlias' in warning
    assert 'Existing keyring items can still be read' in warning
    assert '--collection' in warning and 'persistent destination' in warning
    assert 'cannot be unlocked or read' not in warning
    assert CANARY not in warning and 'fixture-service' not in warning

    # An item that is already saved stays readable, so do not query or warn.
    calls, stream = len(seen), io.StringIO()
    assert reader.warn_default_collection(REF, item_state='unlocked', runner=root, stream=stream) is False
    assert len(seen) == calls and stream.getvalue() == ''

    collection = lambda argv, **options: SimpleNamespace(
        returncode=0, stdout='o "/org/freedesktop/secrets/collection/login"\n')
    assert reader.default_collection_missing(runner=collection) is False
    stream = io.StringIO()
    assert reader.warn_default_collection(REF, item_state='missing', runner=collection, stream=stream) is False
    assert stream.getvalue() == ''

    failed = lambda argv, **options: SimpleNamespace(returncode=1, stdout='')
    assert reader.default_collection_missing(runner=failed) is False
    assert reader.warn_default_collection({'store': 'keychain', 'service': 's', 'account': 'a'},
                                          item_state='missing', runner=root, stream=stream) is False


@pytest.mark.parametrize('reason', ['credential_unavailable', 'credential_item_missing'])
def test_public_catalog_still_falls_back_when_the_key_is_missing(monkeypatch, reason):
    calls = []

    def fail(ref):
        raise ValueError(reason)

    monkeypatch.setattr(opencode_go_models.llm_secret_reader, 'read_ref', fail)
    monkeypatch.setattr(opencode_go_models.native_server_models, 'model_payload',
                        lambda *args, **kwargs: calls.append(kwargs) or
                        {'data': [{'id': 'fixture-chat', 'type': 'chat'}]})
    rows = opencode_go_models.read_models({'credential_ref': REF}, public_if_key_missing=True)
    assert rows['fixture-chat']['id'] == 'fixture-chat'
    assert calls == [{'user_agent': opencode_go_models.native_connections.GO_HTTP_USER_AGENT, 'timeout': 3}]


def test_public_catalog_does_not_hide_other_credential_failures(monkeypatch):
    def fail(ref):
        raise ValueError('credential_timeout')

    monkeypatch.setattr(opencode_go_models.llm_secret_reader, 'read_ref', fail)
    with pytest.raises(ValueError, match='^credential_timeout$'):
        opencode_go_models.read_models({'credential_ref': REF}, public_if_key_missing=True)


def test_balance_worker_names_a_missing_secret_service_item(monkeypatch, capsys, tmp_path):
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'backends': {'deepseek': {'credential_ref': REF}}}))
    monkeypatch.setattr(sys, 'argv', ['deepseek_worker.py', '--manifest', str(manifest)])
    monkeypatch.setattr(worker.runpy, 'run_path',
                        lambda _: {'read_ref': lambda ref: (_ for _ in ()).throw(
                            ValueError('credential_item_missing'))})
    monkeypatch.setattr(worker, 'fetch_balance', lambda *args: pytest.fail('HTTP after a missing key'))
    with patch.dict(os.environ):
        assert worker.main() == 1
    assert json.loads(capsys.readouterr().out) == {'ok': False, 'reason': 'balance_key_missing'}


def test_hermes_names_a_missing_secret_service_item(monkeypatch):
    monkeypatch.setattr(telegram_settings, 'validate_ref', lambda ref: ref)
    monkeypatch.setattr(telegram_settings, 'reader', lambda: {
        'read_ref': lambda ref: (_ for _ in ()).throw(ValueError('credential_item_missing'))})
    failures = []
    assert telegram_settings.read_token(REF, on_failure=lambda code, rc: failures.append((code, rc))) == ''
    assert failures == [('secret-service-item-missing', None)]
