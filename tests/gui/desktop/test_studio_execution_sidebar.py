"""生产 Qt Quick 侧栏：合成记录、实际排版/键鼠事件，无后台及模型。"""
import copy
import json

import pytest
from PySide6.QtCore import QPoint, QSettings, Qt

from deskpal.gui.preferences import GuiPreferences
from deskpal.gui.studio_surface import StudioSurface
from deskpal.gui.records import studio_operation_records
from tests.support.studio import click, named, populate, visible_text


def synthetic_review():
    evidence = dict(type='memory_evidence', content='小鱼想尝试种一株植物。' * 35,
        status='candidate', source_origin='character_reflection', source_time='2026-11-16T07:00:00+00:00',
        uncertainty='这是角色的设想，不代表已经实施。', reason='来自已保存的自主思考')
    results = [dict(tool_name='memory_search', call_id='lookup', success=True, outcome='known',
                    output=dict(items=[dict(id='synthetic-memory', content=json.dumps(evidence, ensure_ascii=False))])),
               dict(tool_name='reflection_record', call_id='thought', success=True, outcome='known',
                    output=dict(topic='关于自己的兴趣', content='先从观察植物开始。\n<script>bad()</script>', reason='尚未选择具体植物'))]
    return dict(status='Failed', title='回头想想自己的兴趣与还没有完成的打算。' * 8,
        task=dict(error='synthetic AttributeError', result=dict(tool_results=results, failure_code="network",
                        failure_detail=dict(network_reason="disconnected"))))


@pytest.fixture
def surface(qtbot, tmp_path):
    prefs = GuiPreferences(QSettings(str(tmp_path / 'prefs.ini'), QSettings.Format.IniFormat))
    widget = StudioSurface()
    qtbot.addWidget(widget)
    attached = []
    review = synthetic_review()
    chat = dict(id='daily', default='daily', available=True, modelReady=True, canSend=True,
        items=[], reviews={'task': dict(review=review, records=studio_operation_records(review))})
    def attach():
        attached.append(True)
        widget.port.publish('init', dict(mode='main', lifecycle='Ready', prefs=dict(execution_width=prefs.execution_width)))
        populate(widget, **chat)
    def action(name, args):
        if name == 'preference' and args.get('key') == 'execution_width':
            assert prefs.set_execution_width(args['value'])
            widget.port.publish('prefs', dict(execution_width=prefs.execution_width))
    widget.port.attached.connect(attach)
    widget.port.action.connect(action)
    widget.resize(1400, 820)
    widget.show()
    widget.load_studio()
    qtbot.waitUntil(lambda: bool(attached), timeout=15000)
    yield widget, prefs, chat, attached
    widget.release_studio()


def open_records(qtbot, widget):
    click(qtbot,widget,"执行记录")
    widget.port.publish("record",dict(id="task"))
    qtbot.waitUntil(lambda: "检索记忆" in visible_text(widget))


def test_notice_and_execution_actions_are_main_window_only(surface,qtbot):
    widget, _, chat, _ = surface
    notice = dict(id="n",task_id="task",body="任务未完成",kind="system_notice",has_execution_record=True)
    populate(widget, **{**chat,"items":[notice]})
    commands=[]
    widget.port.action.connect(lambda op,args:commands.append((op,args)))
    click(qtbot,widget,"查看执行记录")
    assert ("records",{"id":"task"}) in commands
    widget.port.publish("init",dict(mode="pet",lifecycle="Ready",prefs={}))
    assert "执行记录" not in visible_text(widget)


def test_readable_results_and_raw_data_are_separate(surface,qtbot):
    widget, _, chat, _ = surface
    open_records(qtbot,widget)
    assert "思考已保存 · 收尾未完成" in visible_text(widget)
    assert "与模型服务的连接中途断开了。" in visible_text(widget)
    assert "memory_evidence" not in visible_text(widget)
    click(qtbot,widget,"找到 1 条相关记忆")
    qtbot.waitUntil(lambda: "一株植物" in visible_text(widget))
    populate(widget, **chat)
    assert "一株植物" in visible_text(widget)
    assert "synthetic AttributeError" not in visible_text(widget)


def test_mouse_and_keyboard_resize_persist_and_reload(surface,qtbot):
    widget,prefs,_,attached=surface
    open_records(qtbot,widget)
    grip=named(widget,"resizeRecords")
    qtbot.waitUntil(lambda:grip.property("visible") and grip.property("height")>100)
    start=grip.mapToScene(QPoint(3,90)).toPoint()
    end=start-QPoint(60,0)
    qtbot.mousePress(widget.view,Qt.LeftButton,pos=start)
    qtbot.mouseMove(widget.view,end)
    qtbot.mouseRelease(widget.view,Qt.LeftButton,pos=end)
    qtbot.waitUntil(lambda:prefs.execution_width>=470)
    width=prefs.execution_width
    grip.forceActiveFocus()
    qtbot.keyClick(widget.view,Qt.Key_Right)
    assert prefs.execution_width==width-20
    widget.load_studio()
    open_records(qtbot,widget)
    qtbot.waitUntil(lambda:abs(named(widget,"executionPanel").width()-prefs.execution_width)<2)


def test_narrow_and_expanded_records_return_to_the_same_composer(surface,qtbot):
    widget, _, _, _ = surface
    field=named(widget,"composer")
    open_records(qtbot,widget)
    click(qtbot,widget,"展开")
    qtbot.waitUntil(lambda:named(widget,"executionPanel").width()>=850)
    click(qtbot,widget,"收起")
    widget.resize(620,720)
    qtbot.waitUntil(lambda:not named(widget,"resizeRecords").isVisible())
    assert named(widget,"executionPanel").width()<=620
    click(qtbot,widget,"×")
    assert field is named(widget,"composer") and field.isVisible()


def test_preferences_validate_width_and_result_projection_keeps_facts(qapp, tmp_path):
    settings = QSettings(str(tmp_path / 'prefs.ini'), QSettings.Format.IniFormat)
    prefs = GuiPreferences(settings)
    assert prefs.execution_width == 420
    for bad in [True, 0, 339, 721, 500.5, '500']:
        assert not prefs.set_execution_width(bad)
    assert prefs.set_execution_width(600)
    assert GuiPreferences(settings).execution_width == 600
    settings.setValue('gui/execution_width', 'invalid')
    assert prefs.execution_width == 420
    review = synthetic_review()
    original = copy.deepcopy(review)
    records = studio_operation_records(review)
    assert records[0]['display_name'] == '检索记忆'
    assert records[1]['display_name'] == '记录自主思考'
    assert review == original and all(row['result']['success'] is True for row in records)
