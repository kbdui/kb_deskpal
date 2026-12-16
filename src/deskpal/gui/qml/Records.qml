import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id:side
    required property var entries
    property string status:""
    property string failure:""
    property bool expanded:false
    property bool canExpand:false
    readonly property bool stored:entries.some(row=>row.result?.tool_name==="reflection_record" && row.result.success)
    signal toggle()
    signal closed()
    color:Theme.canvas
    ColumnLayout {
        anchors.fill:parent; anchors.margins:Theme.gap
        RowLayout {
            Caption { heading:true; text:"执行记录" }
            Button { flat:true; visible:side.canExpand; text:side.expanded?"收起":"展开"; onClicked:side.toggle() }
            ToolButton { text:"×"; Accessible.name:"关闭执行记录"; onClicked:side.closed() }
        }
        Caption { visible:!!text; muted:true; text:side.status==="Failed" && side.stored?"思考已保存 · 收尾未完成":Theme.status(side.status) }
        Caption { text:side.failure; visible:!!text; color:Theme.danger }
        Caption { text:"当前没有可查看的执行记录。"; visible:!side.entries.length; muted:true }
        ListView {
            id:log; Layout.fillWidth:true; Layout.fillHeight:true; clip:true; spacing:10
            model:side.entries
            ScrollBar.vertical:ScrollBar {}
            delegate:Panel {
                id:record
                required property var modelData
                readonly property var result:modelData.result||{}
                readonly property var memories:result.tool_name==="memory_search" && result.success?result.output?.items||[]:[]
                width:log.width-10
                Caption { text:record.modelData.display_name||"工具操作"; font.bold:true }
                Caption { muted:true; text:record.result.outcome==="unknown"?"结果待核实":record.modelData.result?(record.modelData.result.success?"已完成":"未完成"):Theme.status(record.modelData.attempt?.status)||"尚未返回结果" }
                Button { id:memory; visible:!!record.memories.length; text:"找到 "+record.memories.length+" 条相关记忆"; checkable:true; flat:true }
                Repeater {
                    model:memory.checked?record.memories:[]
                    Caption { required property var modelData; text:Theme.describe(modelData.content) }
                }
                Caption { text:record.memories.length?"":(record.modelData.summary||Theme.describe(record.modelData.result?.output||record.modelData.result?.error||record.modelData.step?.arguments)).slice(0,1600); visible:!!text }
                Button { flat:true; text:"查看完整记录"; onClicked:hub.info("操作详情",desktop.details(record.modelData)) }
            }
        }
    }
}
