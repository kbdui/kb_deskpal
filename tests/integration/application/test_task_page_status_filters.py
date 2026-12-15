"""Real desktop task filtering uses SQL pagination over synthetic local tasks."""

import pytest

from deskpal.application.desktop import DesktopFacade
from deskpal.application.factory import create_application
from deskpal.config import load_config
from deskpal.planner.models import Plan
from deskpal.tasks.models import TaskStatus
from deskpal.tools.models import ToolCall, ToolResult


def synthetic_config(tmp_path):
    return load_config(environ={"DESKPAL_LLM_PROVIDER": "offline",
        "DESKPAL_WORKSPACE_DIR": str(tmp_path / "workspace"),
        "DESKPAL_DATA_DIR": str(tmp_path / "data"),
        "DESKPAL_MEMORY_EMBEDDING_PROVIDER": "disabled"})


def seed_tasks(app):
    states = [TaskStatus.CANCELLED, TaskStatus.WAITING, TaskStatus.COMPLETED,
              TaskStatus.NEEDS_REVIEW, TaskStatus.CREATED, TaskStatus.PLANNING,
              TaskStatus.CANCELLED, TaskStatus.WAITING, TaskStatus.RUNNING,
              TaskStatus.COMPLETED, TaskStatus.NEEDS_REVIEW, TaskStatus.FAILED]
    for index, state in enumerate(states):
        task = app.tasks.create(f"synthetic task {index}")
        if state in {TaskStatus.WAITING, TaskStatus.RUNNING, TaskStatus.COMPLETED}:
            app.tasks.update_status(task.id, TaskStatus.PLANNING)
        if state == TaskStatus.COMPLETED: app.tasks.update_status(task.id, TaskStatus.RUNNING)
        if state != TaskStatus.CREATED: app.tasks.update_status(task.id, state)
    return app.tasks.page_summaries(limit=100)["items"]


def test_facade_task_filters_page_over_matching_rows_not_unfiltered_pages(tmp_path):
    with create_application(synthetic_config(tmp_path)) as app:
        seeded = seed_tasks(app)
        facade = DesktopFacade(app)
        desired = ["Waiting", "NeedsReview"]
        expected = [item["id"] for item in seeded if item["status"] in desired]
        first = facade.execute("tasks", {"statuses": desired, "limit": 2})
        second = facade.execute("tasks", {"statuses": desired, "limit": 2, "offset": 2})
        empty = facade.execute("tasks", {"statuses": desired, "limit": 2, "offset": 4})
        assert [item["id"] for item in first["items"] + second["items"]] == expected
        assert first["has_more"] and not second["has_more"] and not empty["items"]
        assert {item["status"] for item in first["items"]} == set(desired)
        assert all("request" not in item and "result" not in item for item in first["items"])
        assert [item["id"] for item in facade.execute("tasks", {"limit": 100})["items"]] == [item["id"] for item in seeded]
        single = facade.execute("tasks", {"status": "Waiting"})
        assert len(single["items"]) == 2 and all(item["status"] == "Waiting" for item in single["items"])
        active = app.task_page(statuses=(TaskStatus.CREATED, TaskStatus.PLANNING, TaskStatus.RUNNING))
        assert {item["status"] for item in active["items"]} == {"Created", "Planning", "Running"}


def test_arrangements_page_excludes_chat_before_paging_and_keeps_actionable_work(tmp_path):
    with create_application(synthetic_config(tmp_path)) as app:
        facade = DesktopFacade(app)
        plan = Plan(steps=(ToolCall("time", {}), ToolCall("calendar_list", {}), ToolCall("time", {})), action="continue")

        def completed(title, *, executed=False, proactive=False):
            task = app.tasks.create(title)
            if proactive:
                app.journal.set_origin(task.id, "proactive", "合成后台触发")
            app.tasks.update_status(task.id, TaskStatus.PLANNING)
            if executed:
                app.journal.save_plan(task.id, plan, tuple(app.tools.list_tools()), str(app.core.workspace_dir))
            app.tasks.update_status(task.id, TaskStatus.RUNNING)
            if executed:
                for index in range(len(plan.steps)):
                    attempt = app.journal.start_step(task.id, index)
                    app.journal.finish_step(attempt.id, ToolResult(True))
            app.tasks.update_status(task.id, TaskStatus.COMPLETED)
            return task.id

        old_work = completed("较早的委托", executed=True)
        chat = completed("普通聊天")
        new_work = completed("刚完成的委托", executed=True)
        app.journal.record_web_search(new_work, ToolResult(True, tool_name="deepseek_web_search"))
        background = completed("后台检查", executed=True, proactive=True)
        waiting = app.tasks.create("需要补充后继续的委托")
        app.tasks.update_status(waiting.id, TaskStatus.PLANNING)
        app.tasks.update_status(waiting.id, TaskStatus.WAITING)
        planning = app.tasks.create("已经生成工具计划的委托")
        app.tasks.update_status(planning.id, TaskStatus.PLANNING)
        app.journal.save_plan(planning.id, plan, tuple(app.tools.list_tools()), str(app.core.workspace_dir))
        app.tasks.create("刚收到的普通消息")

        query = {"status": "Completed", "arrangements_only": True, "limit": 1}
        first = facade.execute("tasks", query)
        second = facade.execute("tasks", {**query, "offset": 1})
        assert [item["id"] for item in first["items"] + second["items"]] == [new_work, old_work]
        assert first["has_more"] and not second["has_more"]
        expected_tools = [{"name": "当前时间", "calls": 2}, {"name": "查看日程", "calls": 1}]
        assert first["items"][0]["tool_summary"] == [{"name": "联网搜索", "calls": 1}, *expected_tools]
        assert second["items"][0]["tool_summary"] == expected_tools
        ongoing = facade.execute("tasks", {"statuses": ["Created", "Planning", "Waiting"], "arrangements_only": True})
        assert {item["id"] for item in ongoing["items"]} == {planning.id, waiting.id}
        all_done = facade.execute("tasks", {"status": "Completed"})
        assert {item["id"] for item in all_done["items"]} == {old_work, chat, new_work, background}
        assert all("tool_summary" not in item for item in all_done["items"])


@pytest.mark.parametrize("parameters", [
    {"status": 1}, {"status": "bad"}, {"status": None}, {"statuses": "Waiting"},
    {"statuses": []}, {"statuses": ["Waiting"] * 10}, {"statuses": ["Waiting", "Waiting"]},
    {"statuses": ["Waiting", "not-a-state"]}, {"statuses": [True]},
    {"status": "Waiting", "statuses": ["Waiting"]}, {"unknown": "Waiting"},
])
def test_facade_rejects_invalid_task_filters(tmp_path, parameters):
    with create_application(synthetic_config(tmp_path)) as app:
        with pytest.raises(ValueError): DesktopFacade(app).execute("tasks", parameters)


def test_storage_rejects_untyped_statuses_before_query(tmp_path):
    with create_application(synthetic_config(tmp_path)) as app:
        for statuses in [("Waiting",), (), (TaskStatus.WAITING, TaskStatus.WAITING)]:
            with pytest.raises(ValueError): app.tasks.page_summaries(statuses=statuses)
