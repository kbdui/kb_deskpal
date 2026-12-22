import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id:general
    Connections {
        target:hub
        function onResult(kind,d) { if(kind==="clear") { connection.clear(); restored.clear() } }
    }
    spacing:Theme.gap
    readonly property var quiet:hub.dataSets.policy?.quiet||{}
    readonly property var config:hub.dataSets.model_connection||{}
    readonly property var thinking:hub.dataSets.reflection||{}
    function time(n) { return String(Math.floor((n||0)/60)).padStart(2,"0")+":"+String((n||0)%60).padStart(2,"0") }
    Panel {
        visible:hub.setting==="model"
        enabled:!!general.config.revision
        ModelConnection {
            id:connection
            config:general.config
            onTestRequested:hub.send("inline-connection-test")
            onSaveRequested:value=>hub.send("inline-connection-save",{secret:value})
        }
    }
    Panel {
        visible:hub.setting==="notifications"
        SettingRow { title:"桌面通知"; Switch { checked:!!hub.prefs.notifications_enabled; onClicked:hub.pref("notifications_enabled",checked) } }
        SettingRow { title:"安静时段"; Switch { enabled:!!hub.dataSets.policy?.quiet; checked:general.quiet.quiet_start!==general.quiet.quiet_end; onClicked:hub.pref("quiet_enabled",checked) } }
        Repeater {
            model:[["quiet_start","开始时间"],["quiet_end","结束时间"]]
            SettingRow {
                required property var modelData
                title:modelData[1]
                TextField {
                    Layout.preferredWidth:104; enabled:!!hub.dataSets.policy?.quiet
                    text:general.time(general.quiet[modelData[0]])
                    inputMask:"99:99"; validator:RegularExpressionValidator { regularExpression:/([01][0-9]|2[0-3]):[0-5][0-9]/ }
                    onEditingFinished:if(acceptableInput && text!==general.time(general.quiet[modelData[0]]))hub.pref(modelData[0],text)
                }
            }
        }
        SettingRow { title:"定时提醒可突破免打扰"; Switch { enabled:!!hub.dataSets.policy?.quiet; checked:!!general.quiet.reminder_bypass; onClicked:hub.pref("reminder_bypass",checked) } }
        SettingRow { title:"关闭主窗口后留在托盘"; Switch { checked:!!hub.prefs.close_to_tray; onClicked:hub.pref("close_to_tray",checked) } }
    }
    Panel {
        visible:hub.setting==="proactive"; enabled:!!general.thinking.interval_hours
        Caption {
            visible:hub.dataSets.settings?.proactive_enabled===false
            text:"主动行为总开关已关闭。请在配置文件的 [proactive] 下设置 enabled = true 后重启。实验版配置位于 .explore/config.toml。"
        }
        SettingRow { title:"开启自由思考"; help:"由角色在空闲时选择主题"; Switch { id:free; checked:!!general.thinking.free_enabled } }
        SettingRow { title:"思考间隔（小时）"; help:"更改后重新计时"; SpinBox { id:interval; from:1; to:168; editable:true; value:general.thinking.interval_hours||1; wheelEnabled:false } }
        SettingRow { title:"24 小时内次数上限"; help:"与自主行动共用上限，尽量保留一次自由思考。上限为一次时轮流安排。关闭自由思考仍可执行已排期的目标。"; SpinBox { id:daily; from:1; to:24; editable:true; value:general.thinking.daily_limit||1; wheelEnabled:false } }
        Button { text:"保存"; highlighted:true; Layout.alignment:Qt.AlignRight; onClicked:hub.send("reflection-settings-save",{free_enabled:free.checked,interval_hours:interval.value,daily_limit:daily.value}) }
    }
    Panel {
        visible:hub.setting==="data"
        SettingRow { visible:hub.lifecycle==="CleanupBlocked"; title:"隐私清理待完成"; Button { text:"重试清理"; onClicked:hub.send("cleanup") } }
        SettingRow { title:"当前角色的数据"; Button { text:"导出备份"; enabled:!!hub.dataSets.role_profiles?.selected_id; onClicked:hub.send("backup") } }
        SettingRow { title:"恢复为新角色"; stacked:true
            RowLayout {
                TextField { id:restored; Layout.fillWidth:true; maximumLength:120; placeholderText:"角色名称" }
                Button { text:"选择备份"; enabled:!!restored.text.trim(); onClicked:hub.send("restore",{name:restored.text}) }
            }
        }
        SettingRow {
            title:"清空会话记录"; help:"清除所选会话的聊天和工作上下文，保留长期记忆。"; stacked:true
            ColumnLayout {
                ComboBox { id:history; Layout.fillWidth:true; model:(hub.chat.sessions||[]).map(s=>s.title) }
                Flow {
                    Layout.fillWidth:true
                    Button { text:"加载更多"; visible:!!hub.chat.moreSessions; onClicked:hub.send("more-sessions") }
                    Button { text:hub.chat.archived?"当前会话":"已归档"; onClicked:hub.send("archived-sessions") }
                    Button { text:"清空所选会话"; enabled:history.currentIndex>=0
                        onClicked:{let item=hub.chat.sessions[history.currentIndex];hub.confirm("确认清空","「"+item.title+"」的聊天记录将无法恢复，独立长期记忆保留。",()=>hub.send("clear-history",{id:item.id}))} }
                }
            }
        }
    }
}
