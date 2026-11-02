import io
import json
import urllib.error

import pytest

from teststation.cluster.gcp_reporter import MAX_RESPONSE_BYTES, build_report


TEMPLATE = {'summary': 'Template result', 'method': 'template_v1', 'requires_human_review': True}


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setattr('time.sleep', lambda seconds: None)
    monkeypatch.delenv('GCP_API_KEY', raising=False)
    monkeypatch.delenv('GCP_MODEL', raising=False)


def configure(monkeypatch):
    monkeypatch.setenv('GCP_API_KEY', 'unit-test-key')
    monkeypatch.setenv('GCP_MODEL', 'gemini-test-model')


def test_no_key_never_calls_cloud(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail('cloud must be disabled without a key')
    monkeypatch.setattr('urllib.request.urlopen', unexpected)
    assert build_report({}, TEMPLATE) is TEMPLATE


def test_key_without_valid_model_reports_configuration_error(monkeypatch):
    configure(monkeypatch)
    monkeypatch.setenv('GCP_MODEL', '../../other?key=secret')
    assert build_report({}, TEMPLATE)['llm_status'] == 'configuration_error'


def test_vertex_request_is_evidence_only_and_report_only(monkeypatch):
    configure(monkeypatch)

    def respond(request, timeout):
        assert timeout == 60
        assert request.full_url == ('https://aiplatform.googleapis.com/v1/publishers/'
                                    'google/models/gemini-test-model:generateContent')
        assert request.get_header('X-goog-api-key') == 'unit-test-key'
        body = json.loads(request.data)
        assert 'tools' not in body
        evidence = json.loads(body['contents'][0]['parts'][0]['text'])
        assert set(evidence) == {'execution', 'reference', 'triage'}
        return io.BytesIO(json.dumps({'candidates': [{'finishReason': 'STOP', 'content': {
            'parts': [{'text': 'hidden reasoning', 'thought': True}, {'text': 'Check probe alignment.'}]}}]}).encode())

    monkeypatch.setattr('urllib.request.urlopen', respond)
    result = build_report({'execution': {'mode': 'simulation'}, 'reference': {}, 'triage': {},
                           'api_key': 'must-not-send', 'action': 'start_hardware'}, TEMPLATE)
    assert result['summary'] == 'Check probe alignment.'
    assert result['method'] == 'gcp_vertex_gemini'
    assert result['requires_human_review']
    assert result['llm_status'] == 'completed'
    assert TEMPLATE['method'] == 'template_v1'


@pytest.mark.parametrize('response', [b'not JSON', b'{}', b'{"candidates": []}',
    b'{"candidates": [{"finishReason": "SAFETY"}]}', b'x' * (MAX_RESPONSE_BYTES + 1)])
def test_bad_response_keeps_template(monkeypatch, response):
    configure(monkeypatch)
    monkeypatch.setattr('urllib.request.urlopen', lambda *a, **k: io.BytesIO(response))
    result = build_report({}, TEMPLATE)
    assert result['method'] == 'template_v1'
    assert result['summary'] == TEMPLATE['summary']
    assert result['llm_status'] != 'completed'


@pytest.mark.parametrize('error,status', [
    (urllib.error.HTTPError('https://example.invalid', 403, 'sensitive server text', {}, None), 'http_403'),
    (TimeoutError('secret-value'), 'timeout')])
def test_cloud_failure_does_not_leak_error_or_key(monkeypatch, error, status):
    configure(monkeypatch)
    def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr('urllib.request.urlopen', fail)
    result = build_report({}, TEMPLATE)
    assert result['llm_status'] == status
    assert 'sensitive' not in json.dumps(result)
    assert 'unit-test-key' not in json.dumps(result)
    assert 'secret-value' not in json.dumps(result)


def test_gcp_check_without_key_is_not_reported_as_cloud_success(capsys):
    from teststation.cluster.gcp_reporter import main
    assert main([]) == 1
    assert json.loads(capsys.readouterr().out)['llm_status'] == 'disabled_missing_key'


@pytest.mark.parametrize('finish,status', [('MAX_TOKENS', 'max_tokens'), ('SAFETY', 'blocked'),
                                         ('CONTINUATION', 'incomplete')])
def test_finish_reasons_and_usage_are_distinct(monkeypatch, finish, status):
    configure(monkeypatch)
    def respond(*args, **kwargs):
        return io.BytesIO(json.dumps({'candidates': [{'finishReason': finish,
            'content': {'parts': [{'text': 'partial'}]}}], 'responseId': 'request-123',
            'usageMetadata': {'promptTokenCount': 50, 'thoughtsTokenCount': 1024,
                              'totalTokenCount': 1074, 'untrusted': 'secret'}}).encode())
    monkeypatch.setattr('urllib.request.urlopen', respond)
    result = build_report({}, TEMPLATE)
    assert result['llm_status'] == status
    assert result['llm_finish_reason'] == finish
    assert result['llm_usage']['thoughtsTokenCount'] == 1024
    assert 'untrusted' not in result['llm_usage']
    assert result['llm_response_id'] == 'request-123'


def test_gemini3_report_budget_and_thinking_are_bounded(monkeypatch):
    configure(monkeypatch)
    monkeypatch.setenv('GCP_MODEL', 'gemini-3.8-flash')
    def respond(request, **kwargs):
        config = json.loads(request.data)['generationConfig']
        assert config['maxOutputTokens'] == 8192
        assert config['thinkingConfig'] == {'thinkingLevel': 'LOW'}
        return io.BytesIO(b'{"candidates": []}')
    monkeypatch.setattr('urllib.request.urlopen', respond)
    assert build_report({}, TEMPLATE)['llm_status'] == 'empty_response'


def test_live_check_without_credentials_fails_before_starting_nodes(tmp_path, monkeypatch):
    from teststation.cluster.live_check import check_live
    def unexpected(*args, **kwargs):
        pytest.fail('must not start nodes without cloud credentials')
    monkeypatch.setattr('subprocess.Popen', unexpected)
    path = tmp_path / 'report.json'
    evidence = check_live(path)
    assert evidence['status'] == 'failed'
    assert evidence['checks'] == []
    assert json.loads(path.read_text())['error'] == 'GCP_API_KEY is missing'


def test_transient_timeout_retries_report_once(monkeypatch):
    configure(monkeypatch)
    calls = []
    def respond(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError('temporary')
        return io.BytesIO(b'{"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":"report"}]}}]}')
    monkeypatch.setattr('urllib.request.urlopen', respond)
    report = build_report({}, TEMPLATE)
    assert report['llm_status'] == 'completed'
    assert report['llm_attempts'] == 2
    assert len(calls) == 2


def test_persistent_timeout_has_bounded_attempts(monkeypatch):
    configure(monkeypatch)
    calls = []
    def fail(*args, **kwargs):
        calls.append(1)
        raise TimeoutError()
    monkeypatch.setattr('urllib.request.urlopen', fail)
    report = build_report({}, TEMPLATE)
    assert report['llm_status'] == 'timeout'
    assert report['llm_attempts'] == len(calls) == 2
