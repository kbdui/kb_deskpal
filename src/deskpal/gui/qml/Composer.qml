import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: compose
    color: Theme.base
    implicitHeight: controls.implicitHeight+20
    radius: 10
    border.color: edit.activeFocus ? Theme.accent : Theme.line
    readonly property var files:hub.chat.files||[]
    property string session: ""
    property int revision: -1
    property bool dirty: false
    property bool applying: false
    property var waiting: null
    property var targets: ({})
    readonly property var choices: hub.chat.awaitingInput || []
    readonly property var selection: targets[session] || {}
    readonly property var available: choices.filter(r=>r.task_id+":"+r.revision!==selection.handled)
    readonly property var target: selection.choice === undefined ? (available.length===1 ? available[0] : null) : selection.choice
    readonly property bool stale: !!target && !available.some(r=>r.task_id===target.task_id && r.revision===target.revision)
    readonly property bool blocked: stale || (target===null && available.length>1)
    objectName:"composePanel"
    function pinQuestion() {
        if(session && session===hub.chat.id && selection.choice===undefined && available.length===1)
            choose(available[0])
    }
    function choose(choice) {
        targets=Object.assign({},targets,{[session]:{choice,handled:selection.handled}})
    }
    function apply(d) {
        if(d.id!==hub.chat.id || (session===d.id && d.revision<revision)) return
        if(d.id===session && (dirty || edit.inputMethodComposing)) {
            waiting=d
            return
        }
        applying=true
        session=d.id; revision=d.revision; waiting=null
        if(edit.text!==d.text) { edit.text=d.text; edit.cursorPosition=edit.length }
        applying=false
    }
    function flush() {
        sync.stop()
        if(edit.inputMethodComposing) Qt.inputMethod.commit()
        if(!session || !dirty) return
        if(waiting && waiting.revision>revision && waiting.text!==edit.text && waiting.text) {
            hub.toast("另一窗口更新了草稿，已保留本窗口的输入。")
        }
        if(waiting) revision=Math.max(revision,waiting.revision)
        waiting=null
        dirty=false
        hub.send("draft",{id:session,text:edit.text,base:revision})
    }
    function submit() {
        if(edit.inputMethodComposing || !sendButton.enabled) return
        let submitted=edit.text
        flush()
        if(edit.text!==submitted)return
        if(edit.text.trim() || files.length) hub.send("submit",{id:session,text:edit.text,base:revision,
            target:target?.task_id || "",revision:target?.revision || 0})
    }
    DropArea {
        anchors.fill:parent; z:5
        enabled:edit.enabled && !hub.chat.readingFiles
        onEntered:drag=>drag.accepted=drag.hasUrls
        onDropped:drop=>{
            if(drop.hasUrls){hub.send("upload-drop",{urls:Array.from(drop.urls,u=>u.toString())});drop.acceptProposedAction()}
        }
        Rectangle { anchors.fill:parent; visible:parent.containsDrag; color:Theme.tint; border.color:Theme.accent; radius:10
            Label { anchors.centerIn:parent; text:"松开添加附件" } }
    }
    Timer { id:sync; interval:180; onTriggered:compose.flush() }
    Connections {
        target: desktop
        function onFlush() { compose.flush() }
        function onFocusInput() { edit.forceActiveFocus() }
    }
    Connections {
        target: hub
        function onResult(kind,d) {
            if(kind==="paste-text") edit.paste()
            if(kind==="draft") compose.apply(d)
            if(kind==="chat" || kind==="draft") compose.pinQuestion()
            if(kind==="clear") {
                sync.stop(); compose.dirty=false; compose.targets={}; compose.waiting=null
                compose.applying=true; compose.session=""; compose.revision=-1; edit.clear(); compose.applying=false
            }
            if(kind==="message-accepted" && d.task) {
                let picked=compose.targets[d.id]?.choice
                if(picked && picked.task_id===d.task && picked.revision===d.revision)
                    compose.targets=Object.assign({},compose.targets,{[d.id]:{handled:d.task+":"+d.revision}})
                compose.pinQuestion()
            }
        }
    }
    ColumnLayout {
        id: controls
        x:12; y:10; width:parent.width-24; spacing:6
        RowLayout {
            visible: compose.available.length>0 || compose.stale
            Caption { text:compose.stale?"任务已更新，请重新选择":compose.target?"正在回答 · "+compose.target.question:compose.blocked?"请选择回复对象":"新话题"; color:Theme.accent; maximumLineCount:2; elide:Text.ElideRight }
            Button {
                text:compose.available.length===1 && compose.target?"新话题":"切换"
                onClicked: if(text==="新话题") compose.choose(""); else picker.open()
                Menu {
                    id:picker
                    MenuItem { text:"新话题"; onTriggered:compose.choose("") }
                    Instantiator {
                        model:compose.available
                        MenuItem { required property var modelData; text:(modelData.question||"待补充任务").slice(0,30); onTriggered:compose.choose(modelData) }
                        onObjectAdded:(index,object)=>picker.insertItem(index+1,object)
                        onObjectRemoved:(index,object)=>picker.removeItem(object)
                    }
                }
            }
        }
        Caption { visible:!!hub.chat.readingFiles; text:"正在读取附件…"; muted:true }
        ListView {
            visible:count>0; Layout.fillWidth:true; Layout.preferredHeight:40
            orientation:ListView.Horizontal; clip:true; spacing:6
            onCountChanged:if(count) Qt.callLater(positionViewAtEnd)
            model:compose.files
            delegate:Row {
                id:fileRow
                required property int index
                required property var modelData
                Button {
                    width:Math.min(190,compose.width-90)
                    text:elided.elidedText
                    TextMetrics { id:elided; text:fileRow.modelData.name; elide:Text.ElideMiddle; elideWidth:parent.width-28 }
                    onClicked:hub.send("upload-inspect",{index:fileRow.index})
                }
                ToolButton { text:"×"; Accessible.name:"移除 "+fileRow.modelData.name; onClicked:hub.send("upload-remove",{index:fileRow.index}) }
            }
            ScrollBar.horizontal:ScrollBar {}
        }
        Caption {
            visible:compose.files.length>0
            muted:true; text:"将向 DeepSeek 发送原图或提取的文字。点击文件名预览。"
        }
        ScrollView {
            Layout.fillWidth:true
            Layout.preferredHeight:Math.min(hub.pet?100:180,Math.max(hub.pet?50:78,edit.contentHeight+12))
            background:null
            TextArea {
                id:edit
                objectName:"composer"
                enabled:!!hub.chat.available && !hub.chat.sessionArchived
                textFormat:TextEdit.PlainText; wrapMode:TextEdit.Wrap
                selectByMouse:true; persistentSelection:true
                font.pixelSize:15; padding:5; color:Theme.ink
                background:null
                placeholderText:activeFocus?"":hub.chat.sessionArchived?"恢复会话后可以继续聊天":compose.target?"补充回答，继续原任务":"想到什么，就说给我听。"
                onTextChanged: {
                    if(compose.applying || !compose.session) return
                    compose.dirty=true
                    if(!inputMethodComposing) sync.restart()
                }
                onInputMethodComposingChanged: {
                    if(inputMethodComposing) sync.stop()
                    else if(compose.dirty) sync.restart()
                    else if(compose.waiting) Qt.callLater(function(){ if(compose.waiting && !compose.dirty) compose.apply(compose.waiting) })
                }
                onActiveFocusChanged: if(!activeFocus && !inputMethodComposing) compose.flush()
                Keys.onPressed:event=>{
                    if (event.matches(StandardKey.Paste) && !inputMethodComposing) {
                        event.accepted=true; hub.send("upload-paste"); return
                    }
                    if((event.key===Qt.Key_Return || event.key===Qt.Key_Enter) && !(event.modifiers&Qt.ShiftModifier) && !inputMethodComposing) {
                        event.accepted=true
                        if(!event.isAutoRepeat) compose.submit()
                    }
                }
            }
        }
        RowLayout {
            Button {
                objectName:"filePicker"; text:"＋ 附件"; flat:true
                enabled:edit.enabled && !hub.chat.readingFiles && compose.files.length<4
                ToolTip.visible:hovered; ToolTip.text:"图片、PDF、Office、文本和代码 · 单个 8 MiB，合计 12 MiB"
                onClicked:hub.send("upload-pick")
            }
            Caption { muted:true; text:hub.chat.available && !hub.chat.modelReady?"请先设置模型连接":hub.pet?"Enter 发送":"Enter 发送    Shift + Enter 换行" }
            Button { id:sendButton; highlighted:true; text:"发送"; enabled:!!hub.chat.canSend && !compose.blocked && !hub.chat.readingFiles && (!!edit.text.trim() || compose.files.length>0) && compose.session===hub.chat.id; onClicked:compose.submit() }
        }
    }
}
