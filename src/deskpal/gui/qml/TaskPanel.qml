import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Panel {
    id: card
    required property var item
    readonly property var info:item.info||({})
    readonly property var review:info.review||({})
    readonly property var acts:review.available_actions||[]
    readonly property var requiredTools:review.missing_permissions?.high_risk_tools||[]
    readonly property var labels:({confirm:"确认并继续",reject_tools:"拒绝该操作并继续",cancel:"终止整个请求",task_pause:"暂停",task_continue:"继续",resume:"继续执行",review_uncertain:"核实结果",task_append_requirement:"追加要求"})
    readonly property var actions:[...new Set(acts.concat(["Paused","Created","Planning","Running","Waiting"].includes(review.status)?["task_append_requirement"]:[]))].filter(key=>labels[key])
    function params() { return {id:item.task_id,revision:review.task_revision} }
    color:Theme.canvas
    RowLayout {
        Caption { font.bold:true; text:card.review.title||"正在读取任务…" }
        Label { color:Theme.accent; text:({occurred:"已核实 · 已发生",not_occurred:"已核实 · 未发生"})[card.review.review_verdict]||Theme.status(card.review.status) }
    }
    Caption { text:card.review.blocked_reason||""; color:Theme.danger; visible:!!text }
    Repeater {
        model:card.review.execution_progress?.completed||[]
        Caption { required property var modelData; text:"已完成 · "+(modelData.display_name||modelData.tool_name) }
    }
    Repeater {
        model:card.review.rejected_operations||[]
        Caption { required property var modelData; text:"已跳过 · "+(modelData.summary||modelData.display_name||modelData.tool_name); muted:true }
    }
    Repeater {
        model:card.acts.includes("confirm")?(card.review.steps||[]):[]
        ColumnLayout {
            required property var modelData
            Caption { font.bold:true; text:(modelData.display_name||modelData.tool_name)+(modelData.tool_name==="role_update"?" · 将替换角色卡正文":"") }
            readonly property bool chart:modelData.tool_name==="plot_chart"
            readonly property bool pythonFile:modelData.tool_name==="python_to_file" || chart
            readonly property var args:modelData.arguments||({})
            readonly property string script:(chart?args.transform:args.code)||""
            Caption { text:pythonFile?"新建文件 · "+modelData.arguments.path:""; visible:!!text }
            Caption { text:pythonFile&&modelData.arguments.input_path?"输入文件 · "+modelData.arguments.input_path:""; visible:!!text }
            Caption { text:chart&&args.upload_name?"本轮附件 · "+args.upload_name:""; visible:!!text }
            Caption { visible:chart; text:chart?(({line:"折线图",bar:"柱状图",scatter:"散点图"})[args.kind]+" · "+args.title+"\n横轴 · "+args.x+"    数据系列 · "+Array.prototype.join.call(args.y||[],"、")):"" }
            ToolButton { visible:chart&&!!args.csv_text; text:checked?"收起表格":"查看内联表格"; checkable:true; id:showTable }
            Caption { text:showTable.checked?args.csv_text:""; visible:!!text }
            ToolButton {
                visible:pythonFile&&!!script; text:checked?"收起受限 Python 代码":"查看受限 Python 代码"; checkable:true; id:showCode
            }
            Caption { text:pythonFile?(showCode.checked?script:""):Theme.describe(modelData.arguments); visible:!!text }
        }
    }
    Repeater {
        model:card.acts.includes("confirm")?card.requiredTools:[]
        CheckBox {
            required property var modelData
            text:"允许 "+(card.review.steps?.find(s=>s.tool_name===modelData)?.display_name||modelData)
            checked:(card.info.grants||[]).includes(modelData)
            enabled:!card.info.pending
            onClicked:hub.send("grant",Object.assign(card.params(),{tool:modelData,enabled:checked}))
        }
    }
    Caption { visible:card.acts.includes("cancel"); muted:true; text:(card.acts.includes("reject_tools")?"拒绝仅跳过本轮待授权操作。":"")+"终止请求不会撤销已完成的操作。" }
    Flow {
        Layout.fillWidth:true; spacing:6
        Repeater {
            model:card.actions
            Button {
                required property string modelData
                text:card.labels[modelData]; highlighted:modelData==="confirm"
                enabled:!card.info.pending && (!highlighted || card.requiredTools.every(t=>card.info.grants?.includes(t)))
                onClicked:{
                    let args=Object.assign(card.params(),{action:modelData})
                    if(["review_uncertain","task_append_requirement"].includes(modelData)) {
                        form.args=args; note.clear(); verdict.currentIndex=Math.max(0,form.verdicts.indexOf(card.review.review_verdict)); form.open()
                    } else hub.send("task-action",args)
                }
            }
        }
        Button { visible:!hub.pet && !!card.review.steps?.length; text:"执行记录"; onClicked:hub.send("records",{id:card.item.task_id}) }
    }
    Dialog {
        id:form; parent:Overlay.overlay; anchors.centerIn:parent; modal:true
        width:Math.min(hub.width-24,430)
        property var args:({})
        property var verdicts:["unknown","occurred","not_occurred"]
        property bool checking:args.action==="review_uncertain"
        title:card.labels[args.action]||""
        ColumnLayout {
            width:parent.width
            Caption { visible:form.checking; text:"保存判断后，原操作不会自动重跑。" }
            ComboBox { id:verdict; objectName:"verdict"; visible:form.checking; model:["尚无法判断","已发生","未发生"] }
            TextField { id:note; objectName:"reviewNote"; Layout.fillWidth:true; placeholderText:form.checking?"备注（选填）":"补充内容" }
            Button { text:"提交"; highlighted:true; enabled:form.checking||!!note.text.trim()
                onClicked:{form.close();hub.send("task-input",Object.assign({},form.args,{verdict:form.verdicts[verdict.currentIndex],text:note.text}))} }
        }
    }
}
