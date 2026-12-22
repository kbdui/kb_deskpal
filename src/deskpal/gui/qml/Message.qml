import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Basic as Basic
import QtQuick.Layouts

ColumnLayout {
    id: msg
    required property var row
    readonly property bool mine: row.kind==="user" || row.kind==="user_message"
    readonly property bool task: row.kind==="task_card"
    spacing:6
    component FileAction: Basic.Button {
        id:action
        implicitWidth:54; implicitHeight:32
        contentItem:Text {
            text:action.text; color:Theme.accent; font.pixelSize:14
            horizontalAlignment:Text.AlignHCenter; verticalAlignment:Text.AlignVCenter
        }
        background:Rectangle {
            radius:Theme.radius; border.color:action.visualFocus?Theme.accent:Theme.line
            color:action.down||action.hovered?Theme.tint:Theme.base
        }
    }
    Loader {
        Layout.fillWidth:true
        active:msg.task; visible:active
        sourceComponent: TaskPanel { item:msg.row }
    }
    RowLayout {
        visible:!msg.task
        Layout.fillWidth:true
        Item { visible:msg.mine; Layout.fillWidth:true }
        Avatar { visible:!msg.mine && msg.row.kind!=="system_notice" }
        Caption {
            Layout.fillWidth:false; Layout.maximumWidth:Math.max(60,msg.width-190)
            muted:true; text:msg.mine?(hub.prefs.user_display_name||"你"):msg.row.kind==="system_notice"?"系统提示":(hub.prefs.character_display_name||"Deskpal")
        }
        Label { visible:!!text; font.pixelSize:11; color:Theme.muted; text:desktop.date(msg.row.created_at||msg.row.recorded_at||"") }
        Avatar { visible:msg.mine; mine:true }
        Item { visible:!msg.mine; Layout.fillWidth:true }
    }
    Rectangle {
        Layout.alignment:msg.mine?Qt.AlignRight:Qt.AlignLeft
        Layout.preferredWidth:msg.mine?Math.min(msg.width*0.9,Math.max(56,body.implicitWidth+28)):msg.width
        implicitHeight:body.contentHeight+16
        color:msg.mine?Theme.tint:msg.row.kind==="system_notice"?Theme.canvas:"transparent"
        radius:10; visible:!msg.task
        clip:true
        Flickable {
            anchors.fill:parent; anchors.margins:8
            contentWidth:Math.max(width,body.contentWidth)
            flickableDirection:Flickable.HorizontalFlick; boundsBehavior:Flickable.StopAtBounds
            ScrollBar.horizontal:ScrollBar {}
            TextEdit {
                id:body
                width:parent.parent.width
                readOnly:true; selectByMouse:true; wrapMode:TextEdit.Wrap
                color:Theme.ink; selectionColor:Theme.accent
                font.pixelSize:15
                textFormat:msg.row.kind==="assistant_message"?TextEdit.RichText:TextEdit.PlainText
                text:textFormat===TextEdit.RichText?desktop.formatted(msg.row.body||"",Theme.dark):(msg.row.body||"")
                onLinkActivated:link=>hub.send("open-web-link",{url:link})
            }
        }
    }
    Flow {
        Layout.fillWidth:true; spacing:6
        visible:implicitHeight>0
        Button { text:"继续阅读"; visible:!!msg.row.body_truncated; onClicked:hub.send("message-part",{id:msg.row.id,offset:msg.row.body_offset||msg.row.body.length}) }
        Button { text:"查看执行记录"; visible:!hub.pet && !!msg.row.has_execution_record && !msg.task; onClicked:hub.send("records",{id:msg.row.task_id}) }
        Button { text:"查看完整排版"; flat:true; visible:msg.row.kind==="assistant_message" && /\$|\x60\x60\x60|\|.*\||\\\[|\\\(/.test(msg.row.body||""); onClicked:hub.send("formatted-message",{id:msg.row.id,dark:Theme.dark}) }
        Button { text:msg.row.returned?"取回原文到输入框":msg.row.retryable?"使用原命令重试":"核查受理结果"; visible:!!msg.row.command_id; onClicked:hub.send(msg.row.returned?"recover":"retry",{id:msg.row.command_id}) }
    }
    Caption { visible:!!text; text:msg.row.state||""; muted:true }
    Repeater {
        model:msg.row.uploads||[]
        RowLayout {
            id:fileRow
            required property var modelData
            Layout.fillWidth:true
            function invoke(action){hub.send(action,{item:msg.row.id,file:modelData.id})}
            Label { Layout.fillWidth:true; elide:Text.ElideMiddle; horizontalAlignment:Text.AlignRight; textFormat:Text.PlainText
                text:modelData.name+" · "+Math.ceil(modelData.size/1024)+" KiB"; color:Theme.ink }
            Button { visible:!!modelData.id; flat:true; text:"预览"; onClicked:fileRow.invoke("upload-view") }
            Button { visible:!!modelData.id && !hub.chat.sessionArchived; flat:true; text:"再用"; onClicked:fileRow.invoke("upload-reuse") }
            Button { visible:!!modelData.id; flat:true; text:"另存"; onClicked:fileRow.invoke("upload-save") }
        }
    }
    Repeater {
        model:msg.row.attachments||[]
        ColumnLayout {
            id:attachment
            required property var modelData
            Layout.fillWidth:true
            readonly property bool chart:!!modelData.chart_sha256
            property string preview:""
            property string problem:""
            function invoke(action) { hub.send(action,{item_id:msg.row.id,attachment_id:modelData.id}) }
            Timer {
                interval:80
                running:attachment.chart && !attachment.preview && !attachment.problem && !!hub.chat.available
                onTriggered:attachment.invoke("chart-preview")
            }
            Connections {
                target:hub; enabled:attachment.chart
                function onResult(kind,value) {
                    if (kind==="chart-preview" && value.item===msg.row.id && value.file===attachment.modelData.id) {
                        attachment.preview=value.url
                        attachment.problem=value.error
                    }
                }
            }
            Rectangle {
                visible:attachment.chart && !attachment.problem
                Layout.fillWidth:true; Layout.maximumWidth:900
                implicitHeight:Math.round(width*7/12)+2
                color:"white"; radius:Theme.radius; border.color:Theme.line
                Image {
                    id:plot
                    anchors.fill:parent; anchors.margins:4
                    asynchronous:true; cache:false; fillMode:Image.PreserveAspectFit
                    source:attachment.preview
                    Accessible.name:attachment.modelData.chart_title||"数据图表"
                    onStatusChanged:if(status===Image.Error)attachment.problem="无法显示原图。"
                }
                BusyIndicator { anchors.centerIn:parent; running:parent.visible && plot.status!==Image.Ready }
            }
            Caption { muted:true; text:attachment.problem; visible:!!text }
            RowLayout {
                Layout.fillWidth:true
                Caption { text:attachment.modelData.name||attachment.modelData.path||"工作区文件" }
                FileAction { visible:!!attachment.problem; text:"重试"; onClicked:{ attachment.preview=""; attachment.problem="" } }
                FileAction { visible:!!attachment.modelData.openable; text:"打开"; onClicked:attachment.invoke("attachment-open") }
                FileAction { text:"定位"; onClicked:attachment.invoke("attachment-reveal") }
            }
        }
    }
    Repeater {
        model:hub.pet?[]:(msg.row.events||[])
        Button { required property var modelData; text:modelData.title+" · "+desktop.date(modelData.start_at||modelData.due_at||""); Layout.maximumWidth:msg.width; onClicked:hub.send("event",{id:modelData.id}) }
    }
}
