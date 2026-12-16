"""使用临时档案、虚拟时钟及合成网络异常，不发起真实请求。"""
import json
import socket
import ssl
from urllib.error import URLError

import pytest

from deskpal.application.factory import create_application
from deskpal.llm.calls import ModelCallGateway
from deskpal.llm.errors import LLMError, RetryableLLMError
from deskpal.llm.models import LLMResponse
from deskpal.proactive.presentation import activity_page
from deskpal.tasks.models import TaskStatus
from deskpal.tools.models import ToolCall
from tests.integration.agent.test_proactive_controls import enable, setup, until
from tests.unit.response.test_native_json import MESSAGES, remote


@pytest.mark.parametrize("error,category", [
    (socket.gaierror(), "dns"), (ConnectionRefusedError(), "refused"),
    (ConnectionResetError(), "disconnected"), (ssl.SSLCertVerificationError(), "tls_certificate"),
    (OSError(10051, "secret"), "unreachable"),
])
def test_network_failure_diagnostics(error, category):
    calls, diagnostics = [], []

    def transport(request, *, timeout):
        calls.append(timeout)
        raise URLError(error)

    gateway = ModelCallGateway(remote(transport), diagnose=lambda _, d: diagnostics.append(d))
    for purpose in ("planning", "expression"):
        with pytest.raises(LLMError) as failure:
            gateway.bind("t", purpose, lambda: None).chat(MESSAGES)
        assert isinstance(failure.value, RetryableLLMError) == (category != "tls_certificate")
    assert calls == [120, 1.25]
    assert diagnostics[0]["network_reason"] == category
    assert "secret" not in str(diagnostics)


def fail(messages, tools):
    raise RetryableLLMError("synthetic", code="timeout", timeout_ms=120000)


def start(app, model, clock):
    enable(app)
    app.proactive.set_reflection_settings(True, 4, 1)
    conversation = app.conversation_ensure_default()
    model.fn = fail
    app.proactive.poll()
    clock.advance(14400)
    app.proactive.poll()
    until(lambda: len(model.requests) == 1 and not app._dispatcher.diagnostics()["active_task_id"])
    app.proactive.poll()
    return conversation["id"]


def test_free_retries_quietly_across_restart_and_respects_budget(setup):
    app, model, _, clock, config = setup
    chat = start(app, model, clock)
    item = activity_page(app, tab="recent", category="reflection")["items"][0]
    assert "120 秒" in item["failure_reason"] and item["retry_at"]
    assert not app.conversation_timeline(chat)["items"]
    assert app.close(timeout=10)
    with create_application(config) as reopened:
        reopened.proactive.clock = clock
        enable(reopened)
        for index, delay in enumerate((60, 180), 1):
            clock.advance(delay - 1)
            reopened.proactive.poll()
            assert len(model.requests) == index
            clock.advance(1)
            reopened.proactive.poll()
            until(lambda: len(model.requests) == index + 1 and not reopened._dispatcher.diagnostics()["active_task_id"])
            reopened.proactive.poll()
        clock.advance(600)
        reopened.proactive.poll()
        assert len(model.requests) == 3
        assert len(json.loads(reopened.proactive._meta("reflection_runs"))) == 1
        assert not reopened.proactive._meta("free_reflection_run")
        assert not reopened.conversation_timeline(chat)["items"]


def test_turning_off_free_thought_cancels_retry(setup):
    app, model, _, clock, _ = setup
    start(app, model, clock)
    app.proactive.set_reflection_settings(False, 4, 1)
    clock.advance(120)
    app.proactive.poll()
    assert len(model.requests) == 1 and not app.proactive._meta("free_reflection_run")


def test_free_recovers_and_never_retries_a_finished_opportunity(setup):
    app, model, _, clock, _ = setup
    chat = start(app, model, clock)
    model.fn = lambda messages, tools: LLMResponse('{"action":"quiet","reply":""}')
    clock.advance(60)
    app.proactive.poll()
    until(lambda: len(model.requests) == 2 and not app._dispatcher.diagnostics()["active_task_id"])
    clock.advance(600)
    app.proactive.poll()
    assert len(model.requests) == 2 and not app.proactive._meta("free_reflection_run")
    assert not app.conversation_timeline(chat)["items"]


def test_free_does_not_replay_tool_on_failure(setup):
    app, model, _, clock, _ = setup
    enable(app)
    chat = app.conversation_ensure_default()

    def request(messages, tools):
        if len(model.requests) == 1:
            return LLMResponse(tool_calls=(ToolCall("echo", {"text": "ok"}, "once"),))
        return fail(messages, tools)

    model.fn = request
    app.proactive.poll()
    clock.advance(14400)
    app.proactive.poll()
    until(lambda: model.requests and not app._dispatcher.diagnostics()["active_task_id"])
    count = len(model.requests)
    clock.advance(600)
    app.proactive.poll()
    assert len(model.requests) == count and not app.proactive._meta("free_reflection_run")
    notice = next(i for i in app.conversation_timeline(chat["id"])["items"] if i["kind"] == "system_notice")
    assert notice["has_execution_record"] and len(app.journal.attempts(notice["task_id"])) == 1


def test_legacy_free_failure_is_only_visible_in_activity(setup):
    app, model, _, clock, _ = setup
    chat = start(app, model, clock)
    task = json.loads(app.proactive._meta("free_reflection_run"))["task_id"]
    with app.store.transaction() as db:
        db.execute("UPDATE task SET error=?,result=? WHERE id=?", ("LLM network request failed",
                   json.dumps(dict(response="这次请求未能完成。", retryable_model_failure=True)), task))
        db.execute("""INSERT INTO conversation_item(id,conversation_id,sequence,kind,task_id,body,use_policy,created_at)
            SELECT id||':assistant_message',?,2,'assistant_message',id,'这次请求未能完成。',use_policy,created_at
            FROM task WHERE id=?""", (chat, task))
    assert not any(i["visible"] for i in app.conversation_timeline(chat)["items"])
    item = activity_page(app, tab="recent", category="reflection")["items"][0]
    assert "网络" in item["failure_reason"]


@pytest.mark.parametrize("tool", [False, True])
def test_user_receives_system_notice_not_character_dialogue(setup, tool):
    app, model, _, _, _ = setup
    chat = app.conversation_ensure_default()

    def request(messages, tools):
        if tool and len(model.requests) == 1:
            return LLMResponse(tool_calls=(ToolCall("echo", {"text": "ok"}, "once"),))
        raise RetryableLLMError("synthetic", code="network", network_reason="dns")

    model.fn = request
    task = app.submit("你好", conversation_id=chat["id"], expected_context_epoch=chat["context_epoch"])
    assert app.wait(task.id, 10).status == TaskStatus.FAILED
    items = app.conversation_timeline(chat["id"])["items"]
    notice = next(i for i in items if i["kind"] == "system_notice")
    assert "DNS" in notice["body"] and notice["has_execution_record"] is tool
    assert ("重新发送" in notice["body"]) != tool
    assert not any(i["kind"] == "assistant_message" for i in items)
