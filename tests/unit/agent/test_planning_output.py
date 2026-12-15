"""模型格式纠错、有限兼容、诊断脱敏和执行边界。"""
import json

import pytest

from deskpal.llm.calls import ModelCallGateway
from deskpal.llm.models import LLMResponse
from deskpal.memory.models import MemoryRecord
from deskpal.planner.llm_planner import LLMPlanner
from deskpal.planner.output import PlanningOutputError
from deskpal.tools.models import ToolCall, ToolSpec
from deskpal.workflow.humanization import HumanizationStore
from deskpal.workflow.store import WorkflowStore
from deskpal.workflow.tasks import PersistentTaskManager


VALID = '{"action":"answer","reply":"我明白你的意思。","organize_memory":false}'


@pytest.mark.parametrize('origin', ['proactive', 'plugin', 'unspecified'])
def test_non_local_user_origin_cannot_submit_memory_management(origin):
    from deskpal.planner.output import parse
    value = json.loads(VALID)
    value['memory_requests'] = [dict(action='forget', quote='忘掉这条记忆', targets=['synthetic'])]
    with pytest.raises(PlanningOutputError) as caught:
        parse(LLMResponse(json.dumps(value)), initial=False, origin=origin, max_steps=8)
    assert caught.value.field == 'memory_requests'


class Responses:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.tools = []
        self.diagnostics = []

    def annotate(self, values):
        self.diagnostics.append(values)

    def chat(self, messages, *, tools=()):
        self.calls.append(messages)
        self.tools.append(tools)
        response = self.responses.pop(0)
        return response if isinstance(response, LLMResponse) else LLMResponse(response)


@pytest.mark.parametrize('wrapper', ['```json\n%s\n```', '\ufeff  %s  ', '```\n%s\n```'])
def test_unambiguous_json_wrapper_does_not_cost_another_model_call(wrapper):
    model = Responses(wrapper % VALID)
    plan = LLMPlanner(model).plan('啊，我刚才很凶吗')
    assert plan.reply == '我明白你的意思。' and plan.organize_memory is False
    assert len(model.calls) == 1


@pytest.mark.parametrize('bad,field,rule', [
    ('{"action":"answer","reply":"普通回复"}', 'response', 'field_set'),
    ('{"action":[],"reply":"普通回复","organize_memory":false}', 'action', 'wrong_type'),
    ('{"action":"answer|clarify|quiet","reply":"回复","organize_memory":false}', 'action', 'invalid_choice'),
    ('{"action":"answer","reply":"回复","organize_memory":"false"}', 'organize_memory', 'wrong_type'),
    ('{"action":"clarify","reply":"哪项？","organize_memory":true}', 'organize_memory', 'clarify_learning'),
    ('{"action":"answer","reply":{},"organize_memory":false}', 'reply', 'wrong_type'),
    ('{"action":"answer","reply":"","organize_memory":false}', 'reply', 'empty_text'),
    ('普通正文，不能冒充带有学习决定的规划结果', 'response', 'json_syntax'),
    ('{"action":"answer","action":"quiet","reply":"回复","organize_memory":false}', 'action', 'duplicate_field'),
])
def test_invalid_output_gets_one_targeted_correction_with_explicit_model_decisions(bad, field, rule):
    model = Responses(bad, VALID)
    plan = LLMPlanner(model).plan('请求')
    assert plan.organize_memory is False
    assert len(model.calls) == 2 and '[FORMAT CORRECTION]' in model.calls[1][0].content
    assert field in model.calls[1][0].content
    assert model.diagnostics[0]['processing_field'] == field
    assert model.diagnostics[0]['processing_rule'] == rule


def test_second_invalid_output_is_classified_and_never_falls_back_to_guessing():
    bad = '{"action":"answer","reply":"PRIVATE_TEXT","organize_memory":1}'
    model = Responses(bad, bad)
    with pytest.raises(PlanningOutputError) as caught:
        LLMPlanner(model).plan('请求')
    assert caught.value.field == 'organize_memory' and caught.value.actual == 'number'
    assert 'PRIVATE_TEXT' not in str(caught.value)
    assert len(model.calls) == 2


def test_ordinary_chat_quiet_is_corrected_before_core_failure():
    model = Responses('{"action":"quiet","reply":"","organize_memory":false}', VALID)
    plan = LLMPlanner(model).plan_context('你好', references=({'kind': 'task_origin', 'data': {'kind': 'user'}},), llm=model)
    assert plan.action == 'answer' and len(model.calls) == 2


def test_late_context_is_included_in_the_same_single_correction_budget():
    model = Responses('{"action":"answer","reply":"回复","organize_memory":false,"context":{"entries":[]}}', VALID)
    assert LLMPlanner(model).plan('请求').reply == '我明白你的意思。'
    assert len(model.calls) == 2 and 'context' in model.calls[1][0].content


def test_post_tool_format_retry_only_repairs_the_ending():
    model = Responses('格式不合约定的正文', VALID)
    history = tuple(
        {'kind': kind, 'source_ref': {'kind': 'dialogue_turn', 'revision': revision},
         'content': f'第{revision}轮{kind}', 'fact': f'第{revision}轮的历史工具事实'}
        for revision in range(1, 4) for kind in ('user_reference', 'assistant_reference', 'tool_fact')
    )
    observations = {'kind': 'execution_observations', 'additional_requirements': ['只讨论，不执行'],
        'authorization_rejections': [{'operations': [{'tool_name': 'example'}]}],
        'results': [{'tool_name': 'task_list', 'success': True, 'outcome': 'known', 'output': {'items': []}}]}
    references = (
        {'kind': 'task_origin', 'data': {'kind': 'user'}},
        {'kind': 'role_context', 'data': {'character_card': {'text': '关心自然接话'}}},
        {'kind': 'context_clock', 'now': '2026-11-20T03:30:00Z'},
        *history, observations, {'kind': 'execution_budget', 'remaining_tool_steps': 1},
        {'kind': 'unorganized_materials', 'items': ['暂未整理的旧材料']},
    )
    memories = tuple(MemoryRecord(f'检索结果{index}') for index in range(8))
    tool = ToolSpec('example', '示例工具', {'type': 'object'})
    plan = LLMPlanner(model).plan_context('你怎么看？', references=references, memories=memories, tools=(tool,), llm=model)
    assert plan.reply == '我明白你的意思。'
    assert model.tools == [(tool,), ()]
    for messages in model.calls:
        instruction = messages[0].content
        assert '[AFTER_TOOLS]' in instruction and 'authorization_rejections' in instruction
        assert '[FIRST_DECISION]' not in instruction and '[PROACTIVE]' not in instruction
        assert json.loads(instruction.splitlines()[-1])['action'] == 'answer'
        assert messages[-1].content == '你怎么看？'
        assert observations in json.loads(messages[-2].content.split('\n', 1)[1])

    first, correction = model.calls
    assert '[TOOLS]' in first[0].content and '[TOOLS]' not in correction[0].content
    assert 'memory_requests' in correction[0].content
    assert '暂未整理的旧材料' in first[-2].content and '暂未整理的旧材料' not in correction[-2].content
    assert '第1轮' in first[-2].content and '第1轮' not in correction[-2].content
    assert '第2轮assistant_reference' in correction[-2].content and '第2轮的历史工具事实' in correction[-2].content
    assert '第3轮user_reference' in correction[-2].content and '关心自然接话' in correction[-2].content
    assert json.loads(correction[1].content.split('\n', 1)[1]) == [memory.content for memory in memories[:6]]
    assert [row['planning_path'] for row in model.diagnostics] == ['after_results', 'finish_correction']
    assert [row['planning_local_tool_count'] for row in model.diagnostics] == [1, 0]

    model = Responses('格式不合约定的正文', LLMResponse(tool_calls=(ToolCall('example', {}, 'call'),)))
    with pytest.raises(PlanningOutputError) as caught:
        LLMPlanner(model).plan_context('你怎么看？', references=references, tools=(tool,), llm=model)
    assert caught.value.field == 'tool_calls'
    assert model.tools == [(tool,), ()]


@pytest.mark.parametrize('bad,shape,reason', [
    ('一段 PRIVATE_REPLY 正文', 'non_json_text', 'expected_value'),
    ('前置说明：' + VALID, 'text_before_object', 'expected_value'),
    (VALID + '\n' + VALID, 'trailing_data', 'extra_data'),
    ('```json\n' + VALID, 'fenced_or_markup', 'expected_value'),
    ('{"action":"answer","reply":"未闭合', 'malformed_object', 'unterminated_string'),
    ('[1,', 'malformed_array', 'expected_value'),
])
def test_ambiguous_output_is_classified_without_recovering_or_logging_text(bad, shape, reason):
    model = Responses(bad, VALID)
    LLMPlanner(model).plan('请求')
    assert len(model.calls) == 2
    assert model.diagnostics[0]['processing_code'] == 'json_invalid'
    assert model.diagnostics[0]['processing_output_shape'] == shape
    assert model.diagnostics[0]['processing_json_error'] == reason
    assert model.diagnostics[0]['processing_json_line'] > 0
    assert 'PRIVATE_REPLY' not in str(model.diagnostics)


@pytest.mark.parametrize('bad', ['{"action":"answer","reply":"PRIVATE_REPLY","PRIVATE_FIELD":"secret"}',
                                 '正文 PRIVATE_REPLY'])
def test_persistent_diagnostics_distinguish_successful_http_and_failed_protocol(tmp_path, bad):
    store = WorkflowStore(tmp_path / 'workflow.sqlite3')
    try:
        records = HumanizationStore(store)
        task = PersistentTaskManager(store).submit('请求', command_id='request')
        model = Responses(bad, VALID)
        gateway = ModelCallGateway(model, reserve=records.reserve_call, finish=records.finish_call, diagnose=records.diagnose_call)
        provider = gateway.bind(task.id, 'planning', lambda: None)
        LLMPlanner(provider).plan('请求')
        rows = sorted(records.call_diagnostics(), key=lambda row: row['slot'])
        first, second = [row['metadata'] for row in rows]
        assert first['error_code'] == 'ok'
        if bad.startswith('{'):
            assert first['processing_code'] == 'fields_invalid'
            assert first['processing_missing_fields'] == ['organize_memory']
            assert first['processing_extra_fields'] == ['unknown']
        else:
            assert first['processing_code'] == 'json_invalid'
            assert first['processing_output_shape'] == 'non_json_text'
            assert first['processing_json_error'] == 'expected_value'
        assert first['planning_path'] == 'initial' and second['planning_path'] == 'general_correction'
        assert first['planning_web_enabled'] == 0 and first['planning_web_result'] == 'not_returned'
        assert first['planning_attempt'] == 1 and first['planning_outcome'] == 'invalid'
        assert second['planning_attempt'] == 2 and second['planning_outcome'] == 'corrected'
        assert 'PRIVATE' not in json.dumps(rows) and 'secret' not in json.dumps(rows)
    finally:
        store.close()


def test_large_receipt_compaction_keeps_controls_and_recent_turn():
    from deskpal.llm.budget import fit_references
    observation=dict(kind='execution_observations',additional_requirements=['继续之前核对'],
        authorization_rejections=[{'operations':['old']}],results=[
            dict(tool_name='document_search',success=True,call_id='round-0-step-0',output={'items':['甲'*5000]}),
            dict(tool_name='time',success=True,call_id='new',output='新结果')])
    rows=[dict(kind='user_reference',content='旧'*1000),dict(kind='assistant_reference',content='旧答'),
          dict(kind='user_reference',content='刚才'),dict(kind='assistant_reference',content='新答'),observation]
    data=fit_references(rows,700)
    assert len(data.encode())<=700
    import json
    saved=json.loads(data)
    assert saved[:-1]==rows[2:4] and saved[-1]['results'][1]==observation['results'][1]
    assert saved[-1]['results'][0]['output']['read_with']=='tool_result_page'
    assert saved[-1]['authorization_rejections']==observation['authorization_rejections']
    assert saved[-1]['additional_requirements']==observation['additional_requirements']
    assert len(observation['results'][0]['output']['items'][0])==5000
