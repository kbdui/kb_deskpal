"""用实际 Qt Quick 控件验证阶段、持续主题和角色习惯。"""
from deskpal.gui.studio_surface import StudioSurface
from tests.support.studio import click, visible_text


def test_work_and_topics_are_distinct_from_chat(qtbot):
    window = StudioSurface()
    qtbot.addWidget(window)
    loads = []
    window.port.action.connect(lambda name, args: loads.append(args) if name == 'load' else None)
    window.resize(1150, 800)
    window.load_studio()
    window.show()
    try:
        window.port.publish("init", dict(mode="main", lifecycle="Ready", prefs={}))
        window.port.publish("route", dict(page="activity"))
        qtbot.waitUntil(lambda: any(x.get('tab') == 'pending' for x in loads))

        def show(row):
            window.port.publish("data", dict(key="activity", request=loads[-1]["request"], value=dict(items=[row])))

        show(dict(id='a', category='work', title='核查表格', stage=2, progress='已读两行',
                  criteria='检查均值', status='pending', receipt_count=1, stop_status='pending'))
        qtbot.waitUntil(lambda: '停止续办' in visible_text(window))
        assert '核查表格' in visible_text(window) and '检查均值' in visible_text(window)
        click(qtbot, window, '持续主题')
        qtbot.waitUntil(lambda: loads[-1].get('tab') == 'topics')
        show(dict(id='b', category='topic', title='天体', origin='character', motivation='好奇星系', status='active'))
        qtbot.waitUntil(lambda: '好奇星系' in visible_text(window))
        assert '停止续办' not in visible_text(window)
        window.port.publish("route", dict(page="settings", setting="role"))
        window.port.publish("data", dict(key="role", value=dict(habits=[dict(content="先核对数据", nature="inferred")],
            self_understanding=[dict(content="我喜欢观察星空")])))
        qtbot.waitUntil(lambda: '先核对数据' in visible_text(window))
        assert '我喜欢观察星空' in visible_text(window)
    finally:
        window.release_studio()
