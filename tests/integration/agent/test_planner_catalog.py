"""工具目录只改变送给模型的定义，不执行动作或改变实际授权。"""
from pathlib import Path
import sqlite3
from runpy import run_path
from types import SimpleNamespace

import pytest

from deskpal.llm.models import LLMResponse
from deskpal.planner.llm_planner import LLMPlanner
from deskpal.planner.output import PlanningOutputError
from deskpal.tools.models import ToolCall, ToolSpec, PermissionLevel

TOOLS = tuple(ToolSpec(f'feature{i}', '操作', {'type': 'object'}, PermissionLevel.CONFIRM)
              for i in range(30))
ANSWER = LLMResponse('{"action":"answer","reply":"好了","organize_memory":false}')
EXPAND = LLMResponse(tool_calls=(ToolCall('load_tool_details'), ToolCall('feature6')))


class Model:
    supports_web_search = True

    def __init__(self, *responses):
        self.responses, self.calls = iter(responses), []

    def chat(self, messages, *, tools=()):
        self.calls.append((messages, tools))
        return next(self.responses)

    chat_with_web_search = chat


def decide(model, origin='user', tools=TOOLS):
    refs = ({'kind': 'task_origin', 'data': {'kind': origin}},
            {'kind': 'role_context', 'data': {'character_card': {'text': '角色'}}},
            {'kind': 'context_clock', 'timezone': 'UTC'})
    return LLMPlanner(model).plan_context('聊个故事', tools=tools, references=refs, llm=model)


def test_chat_only_catalog_and_background_full():
    model = Model(ANSWER, ANSWER, ANSWER)
    assert not decide(model).steps
    assert not decide(model, 'proactive').steps
    model.supports_web_search = False
    decide(model)
    short, full, local = [tools for _, tools in model.calls]
    assert {t.name for t in short} == {'turn_context', 'load_tool_details'}
    assert full == TOOLS and local[:len(TOOLS)] == TOOLS


def test_expansion_discards_entire_draft_and_keeps_permissions():
    call = ToolCall('feature2', {}, 'real')
    model = Model(EXPAND, LLMResponse(tool_calls=(call,)))
    assert decide(model).steps == (call,)
    assert len(model.calls) == 2
    assert all(messages[-1].content.startswith('聊个故事') for messages, _ in model.calls)
    assert model.calls[1][1][:-1] == TOOLS


def test_repeated_catalog_lookup_cannot_reach_executor():
    model = Model(EXPAND, EXPAND, EXPAND)
    with pytest.raises(PlanningOutputError):
        decide(model)
    assert len(model.calls) == 3


def test_live_budget_survives_process_restart_and_failure(tmp_path):
    meter = run_path(str(Path(__file__).resolve().parents[3] / 'scripts/evaluate_character.py'))['Meter']
    path = tmp_path / 'budget.sqlite3'
    first = meter(path, 'case', 1)

    def fail(*args, **kwargs):
        raise TimeoutError()

    first.send = fail
    request = SimpleNamespace(full_url='https://api.deepseek.com/responses', data=b'{}')
    with pytest.raises(TimeoutError):
        first(request, timeout=1)
    second = meter(path, 'case', 1)
    second.send = fail
    with pytest.raises(RuntimeError, match='cap'):
        second(request, timeout=1)
    assert second.used == 1
    with pytest.raises(ValueError):
        meter(path, 'case', 2)


def test_usage_includes_failed_attempts_without_exposing_raw_fields(tmp_path):
    summarize = run_path(str(Path(__file__).resolve().parents[3] / 'scripts/character_usage.py'))['summarize']
    path = tmp_path / '隔离档案.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE task_call_attempt(id, task_id, purpose, status);
            CREATE TABLE model_call_diagnostic(call_id, started_at, metadata);
            INSERT INTO task_call_attempt VALUES(1,'private','planning','finished'),(2,'private','planning','finished');
            INSERT INTO model_call_diagnostic VALUES(1,datetime('now'),'{"processing_code":"json_invalid"}'),
              (2,datetime('now'),'{"input_tokens":30,"output_tokens":5,"planning_attempt":2,"request_id":"secret"}');
        """)
    row, = summarize(path, 1)
    assert row['calls'] == 2 and row['tasks'] == 1 and row['errors'] == 1
    assert row['additional_attempts'] == 1 and row['missing_usage'] == 1
    assert row['input_tokens'] == 30 and row['output_tokens'] == 5
    assert 'private' not in str(row) and 'secret' not in str(row)
