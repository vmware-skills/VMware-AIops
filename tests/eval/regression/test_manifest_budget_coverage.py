"""Offline budget comparisons require all declared tool references."""
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

CASE = 'mf-confirmed-write-shutdown-preview'


@pytest.fixture
def observation(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, 'tiktoken', SimpleNamespace())
    path = Path(__file__).parents[3] / 'scripts/observe_manifest_budget.py'
    spec = importlib.util.spec_from_file_location('observe_budget_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    routing_path = tmp_path / 'model-fit'
    routing_path.mkdir()
    for name in ['model_fit_tasks.py', 'cases.jsonl', 'model_fit_tools.json']:
        (routing_path / name).write_text('fixture', encoding='utf-8')
    rows = {}
    catalog = {('family', 'present'): {'server': 'family', 'name': 'present', 'version': 'fixture'}}

    def prompt(case, scope, tools):
        refs = {(r['server'], r['tool']) for r in case['task_template']['tools']}
        return {'tools': [v for k, v in sorted(tools.items()) if scope == 'all' or k in refs]}

    routing = SimpleNamespace(__file__=str(routing_path / 'model_fit_tasks.py'),
                              catalog=lambda: catalog, cases=lambda: rows,
                              prompt_payload=prompt, case_digest=lambda c: c['id'])
    monkeypatch.setitem(sys.modules, 'model_fit_tasks', routing)
    tool = {'name': 'present', 'description': 'fixture', 'inputSchema': {'type': 'object'}}

    async def tools():
        return [SimpleNamespace(model_dump=lambda **kw: tool)]

    monkeypatch.setattr(module.mcp, 'list_tools', tools)
    monkeypatch.setattr(module.importlib.metadata, 'version', lambda name: 'fixture')
    monkeypatch.setattr(module, 'measure', lambda value: {
        'sha256': 'fixture', 'bytes': len(value),
        'tokens': {'cl100k_base': 10 * len(value), 'o200k_base': 20 * len(value)}})

    def case(name, refs):
        rows[name] = {'id': name, 'task_template': {'tools': [
            {'server': server, 'tool': tool} for server, tool in refs]}}

    def run(*args):
        monkeypatch.setattr(sys, 'argv', ['observe', '--marketplace', str(tmp_path), *args])
        module.main()

    return SimpleNamespace(module=module, case=case, run=run)


def test_all_aiops_refs_missing_are_diagnosed_without_assertion(observation, capsys):
    observation.case(CASE, [('vmware-aiops', 'absent')])
    observation.run()
    result = json.loads(capsys.readouterr().out)
    assert result['reference_coverage']['complete'] is False
    assert result['reference_coverage']['missing'] == [
        {'case_id': CASE, 'server': 'vmware-aiops', 'tool': 'absent'}]
    assert result['selected_aiops_tools'] == []
    assert result['budget_comparison'] == 'incomplete_references'


def test_partial_family_refs_are_not_a_complete_comparison(observation, capsys):
    observation.case(CASE, [('vmware-aiops', 'present'), ('family', 'absent')])
    observation.run()
    result = json.loads(capsys.readouterr().out)
    assert result['missing_route_refs'] == [{'server': 'family', 'tool': 'absent'}]
    assert result['reference_coverage']['missing'][0]['case_id'] == CASE
    assert result['budget_comparison'] == 'incomplete_references'


def test_default_normal_observation_keeps_original_fields(observation, capsys):
    observation.case(CASE, [('vmware-aiops', 'present'), ('family', 'present')])
    observation.run()
    result = json.loads(capsys.readouterr().out)
    assert result['routing_case'] == CASE and result['full_tool_count'] == 1
    assert result['selected_aiops_tools'] == ['present']
    assert result['selected_aiops_manifest']['tokens'] == {'cl100k_base': 10, 'o200k_base': 20}
    assert result['routed_family_tool_count'] == 2 and result['missing_route_refs'] == []
    assert result['reference_context'] == 16384
    assert result['case_sha256'] == CASE and 'routing_module_sha256' in result


def test_batch_excludes_partial_cases_from_budget_maxima(observation, capsys):
    observation.case('complete', [('vmware-aiops', 'present'), ('family', 'present')])
    observation.case('missing', [('vmware-aiops', 'absent')])
    observation.case('family-only', [('family', 'present')])
    observation.run('--all-cases')
    result = json.loads(capsys.readouterr().out)
    summary = result['summary']
    assert summary['case_count'] == 3 and summary['declared_reference_count'] == 4
    assert summary['complete_case_count'] == 2 and summary['incomplete_case_count'] == 1
    assert summary['max_tokens']['routed_family_manifest']['o200k_base'] == 40
    assert summary['missing_references'] == [
        {'case_id': 'missing', 'server': 'vmware-aiops', 'tool': 'absent'}]
    family = next(c for c in result['cases'] if c['routing_case'] == 'family-only')
    assert family['reference_coverage']['complete'] and family['selected_aiops_tools'] == []


def test_window_excess_uses_strict_bound_and_complete_cases_only(observation, capsys, monkeypatch):
    observation.case('complete', [('vmware-aiops', 'present')])
    observation.case('partial', [('vmware-aiops', 'absent')])
    monkeypatch.setattr(observation.module, 'measure', lambda value: {
        'sha256': 'fixture', 'bytes': 1,
        'tokens': {'cl100k_base': 16385, 'o200k_base': 16384}})
    observation.run('--all-cases')
    result = json.loads(capsys.readouterr().out)
    for field in ['selected_aiops_manifest', 'routed_family_manifest']:
        assert result['summary']['over_reference_context'][field] == {
            'cl100k_base': ['complete'], 'o200k_base': []}


def test_no_complete_cases_have_no_comparable_maximum(observation, capsys):
    observation.case('missing', [('vmware-aiops', 'absent')])
    observation.run('--all-cases')
    result = json.loads(capsys.readouterr().out)
    assert result['summary']['complete_case_count'] == 0
    assert result['summary']['max_tokens']['selected_aiops_manifest']['cl100k_base'] is None
    excess = result['summary']['over_reference_context']['routed_family_manifest']
    assert excess['o200k_base'] is None
