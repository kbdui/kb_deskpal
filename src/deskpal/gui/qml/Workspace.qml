import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id:work
    readonly property var config:hub.dataSets.workspace||{}
    Caption { text:work.config.active_path||"正在读取工作区…" }
    Caption { text:"各角色共用此目录。开启自动编辑后，桌面和后台任务可以免确认新增、覆盖、移动和删除其中的文件。"; muted:true }
    Switch {
        text:"允许自动编辑文件"; checked:!!work.config.auto_edit_enabled
        enabled:!work.config.saving && !work.config.restart_required && Number.isInteger(work.config.auto_edit_revision)
        onClicked:hub.send("workspace-edit-save",{enabled:checked})
    }
    Caption { visible:!!work.config.restart_required; text:"重启后使用新目录，原文件留在原目录。\n"+(work.config.configured_path||"") }
    Flow {
        Layout.fillWidth:true; spacing:8
        Button { text:"打开文件夹"; onClicked:hub.send("workspace-open") }
        Button { text:"更改目录"; enabled:!work.config.saving && !work.config.environment_override; onClicked:hub.send("workspace-pick") }
    }
}
