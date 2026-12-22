import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

RowLayout {
    id: chatPage
    spacing:0
    objectName:"chatView"
    property bool records:false
    property bool expanded:false
    property string task:""
    property int sideWidth:hub.prefs.execution_width||410
    readonly property bool overlayMode:width<840 || expanded
    function closeSide() { records=false; expanded=false; task=""; hub.send("close-records") }
    function adjustWidth(value,save) {
        sideWidth=Math.max(340,Math.min(720,width-430,Math.round(value)))
        if(save)hub.pref("execution_width",sideWidth)
    }
    Connections {
        target:hub
        function onResult(kind,d) {
            if(kind==="record" && !hub.pet) { chatPage.records=true; chatPage.task=d.id }
            if(kind==="clear" || kind==="route" || (kind==="chat" && sessions.current!==d.id)) {
                nameField.clear(); sessions.current=hub.chat.id||""; sessions.close(); contextMenu.close(); manage.close(); chatPage.records=false; chatPage.expanded=false; chatPage.task=""
            }
        }
    }
    onVisibleChanged:if(!visible && records) closeSide()
    ColumnLayout {
        Layout.fillWidth:true; Layout.fillHeight:true
        Layout.margins:hub.pet?10:Math.min(24,chatPage.width*0.03)
        visible:!chatPage.overlayMode || !chatPage.records
        spacing:Theme.gap
        RowLayout {
            Avatar { visible:!hub.pet }
            Button {
                id:sessionBtn; objectName:"sessionMenu"
                text:(hub.chat.title||"日常聊天")
                contentItem:RowLayout {
                    Label { text:sessionBtn.text; font:sessionBtn.font; color:Theme.ink; textFormat:Text.PlainText; Layout.fillWidth:true; elide:Text.ElideRight }
                    Label { text:"\ue70d"; font.family:desktop.icons; font.pixelSize:12; color:Theme.muted }
                }
                font.pixelSize:hub.pet?16:19; font.bold:true; flat:true
                Layout.maximumWidth:Math.max(120,chatPage.width-245)
                onClicked:sessions.open()
                ToolTip.visible:hovered && !sessions.visible && !contextMenu.visible
                ToolTip.delay:800
                ToolTip.text:"左键切换会话，右键管理会话"
                MouseArea {
                    anchors.fill:parent; acceptedButtons:Qt.RightButton
                    onClicked:contextMenu.showFor(hub.chat.id, sessionBtn.text, !!hub.chat.sessionArchived)
                }
                Keys.onMenuPressed:contextMenu.showFor(hub.chat.id, text, !!hub.chat.sessionArchived)
                Popup {
                    id:sessions
                    property string current:""
                    y:sessionBtn.height+4; width:Math.min(290,hub.width-50)
                    height:Math.min(list.contentHeight+118,hub.height-110)
                    ColumnLayout {
                        anchors.fill:parent
                        RowLayout {
                            Caption { text:hub.chat.archived?"已归档会话":"会话"; muted:true }
                            Button { text:"+ 新建"; flat:true; visible:!hub.chat.archived; onClicked:manage.showFor(false) }
                        }
                        ListView {
                            id:list; clip:true; Layout.fillHeight:true; Layout.fillWidth:true
                            model:(hub.chat.sessions||[]).filter(s=>!!s.archived===!!hub.chat.archived).sort((a,b)=>Number(b.id===hub.chat.default)-Number(a.id===hub.chat.default))
                            delegate:NavItem {
                                required property var modelData
                                width:list.width; text:modelData.title; selected:modelData.id===hub.chat.id
                                glyph:modelData.id===hub.chat.default?"\ue718":""
                                MouseArea {
                                    anchors.fill:parent; acceptedButtons:Qt.RightButton
                                    onClicked:contextMenu.showFor(modelData.id,modelData.title,modelData.archived)
                                }
                                onClicked:{ sessions.close(); hub.send("session",{id:modelData.id}) }
                            }
                            footer:Button { text:"加载更多"; visible:!!hub.chat.moreSessions; height:visible?implicitHeight:0; onClicked:hub.send("more-sessions") }
                            ScrollBar.vertical: ScrollBar {}
                        }
                        Button { flat:true; text:hub.chat.archived?"返回会话列表":"查看已归档会话"; onClicked:hub.send("archived-sessions") }
                    }
                }
            }
            Item { Layout.fillWidth:true }
            Button { text:hub.pet?"展开":"执行记录"; onClicked:hub.pet?hub.send("expand-chat"):chatPage.records?chatPage.closeSide():hub.send("records") }
        }
        Rectangle { Layout.fillWidth:true; height:1; color:Theme.line }
        ListView {
            id:thread
            objectName:"timeline"
            Layout.fillHeight:true; Layout.fillWidth:true
            spacing:Theme.compact?10:18; clip:true; cacheBuffer:500
            boundsBehavior:Flickable.StopAtBounds
            property bool follow:true
            function bottom() { positionViewAtEnd(); follow=true }
            // 向上滚动时先撤销已排队的跟随，避免可变行高的重新估算拉回底部。
            WheelHandler {
                target:null
                blocking:false
                acceptedDevices:PointerDevice.Mouse | PointerDevice.TouchPad
                onWheel:event=>{
                    if ((event.pixelDelta.y || event.angleDelta.y)>0) thread.follow=false
                    event.accepted=false
                }
            }
            onContentYChanged: if(moving || bar.pressed) follow=atYEnd
            onMovementEnded:follow=atYEnd
            onContentHeightChanged: if(follow && !moving && !bar.pressed) Qt.callLater(autoEnd)
            onHeightChanged:if(follow) Qt.callLater(autoEnd)
            function autoEnd() { if(follow && !moving && !bar.pressed) positionViewAtEnd() }
            ScrollBar.vertical:ScrollBar { id:bar }
            model:desktop.messages
            header: Row {
                spacing:8
                Button { visible:!!hub.chat.more; flat:true; text:"加载更早记录"; onClicked:{thread.follow=false;hub.send("older")} }
                Button { visible:!!hub.chat.history; flat:true; text:"回到最新"; onClicked:{thread.follow=true;hub.send("latest")} }
            }
            delegate: Message { required property var entry; width:thread.width-14; row:entry }
            Connections {
                target:desktop
                function onScroll(reset,index) {
                    if(reset) thread.follow=true
                    if(index>=0) { thread.follow=false; thread.positionViewAtIndex(index,ListView.Center) }
                    else Qt.callLater(thread.autoEnd)
                }
            }
            RoundButton {
                anchors.horizontalCenter:parent.horizontalCenter; anchors.bottom:parent.bottom; anchors.bottomMargin:6
                width:hub.pet?30:38; height:width; z:3
                visible:thread.contentHeight+thread.originY-thread.contentY-thread.height>130
                text:"\ue74b"; font.family:desktop.icons; Accessible.name:"回到底部"
                onClicked:thread.bottom()
            }
        }
        Composer { Layout.fillWidth:true }
    }
    Rectangle {
        objectName:"resizeRecords"
        activeFocusOnTab:true
        Keys.onLeftPressed:chatPage.adjustWidth(chatPage.sideWidth+20,true)
        Keys.onRightPressed:chatPage.adjustWidth(chatPage.sideWidth-20,true)
        visible:chatPage.records && !chatPage.overlayMode
        Layout.fillHeight:true; Layout.preferredWidth:6; color:drag.containsMouse?Theme.tint:Theme.canvas
        MouseArea {
            id:drag; anchors.fill:parent; hoverEnabled:true; cursorShape:Qt.SplitHCursor
            property real start
            onPressed:m=>start=mapToItem(chatPage,m.x,0).x+chatPage.sideWidth
            onPositionChanged:m=>{ if(pressed)chatPage.adjustWidth(start-mapToItem(chatPage,m.x,0).x,false) }
            onReleased:hub.send("preference",{key:"execution_width",value:chatPage.sideWidth})
        }
    }
    Records {
        visible:chatPage.records
        objectName:"executionPanel"
        Layout.preferredWidth:chatPage.overlayMode?chatPage.width:Math.min(chatPage.sideWidth,chatPage.width-430)
        status:hub.chat.recordStates?.[chatPage.task]||""
        failure:hub.chat.recordFailures?.[chatPage.task]||""
        expanded:chatPage.expanded
        canExpand:chatPage.width>=840
        onToggle:chatPage.expanded=!chatPage.expanded
        Layout.fillWidth:chatPage.overlayMode; Layout.fillHeight:true
        entries:hub.chat.records?.[chatPage.task]||[]
        onClosed:chatPage.closeSide()
    }
    Menu {
        id:contextMenu; objectName:"sessionContext"; popupType:Popup.Item
        property string identity:""
        property string titleText:""
        property bool archived:false
        function showFor(key,title,isArchived) {
            if(!key)return
            identity=key; titleText=title; archived=isArchived; popup()
        }
        MenuItem { text:"重命名"; enabled:contextMenu.identity!==hub.chat.default
            onTriggered:manage.showFor(true,contextMenu.identity,contextMenu.titleText) }
        MenuItem { text:contextMenu.archived?"恢复":"归档"; enabled:contextMenu.identity!==hub.chat.default
            onTriggered:{sessions.close();hub.send("archive-session",{id:contextMenu.identity,archived:!contextMenu.archived})} }
        MenuSeparator {}
        MenuItem { text:"删除"; enabled:contextMenu.identity!==hub.chat.default
            onTriggered:{
                let id=contextMenu.identity
                sessions.close()
                hub.confirm("删除会话","「"+contextMenu.titleText+"」的聊天记录和附件将无法恢复。",()=>hub.send("delete-session",{id}))
            }
        }
        MenuItem { text:"新建专项会话"; onTriggered:manage.showFor(false) }
    }
    Dialog {
        id:manage; objectName:"sessionDialog"; parent:Overlay.overlay; anchors.centerIn:parent; modal:true
        width:Math.min(420,hub.width-30)
        property bool updating:false
        property string identity:""
        property string original:""
        function showFor(existing,key="",label="") {
            sessions.close(); updating=existing; identity=key; original=label
            nameField.text=label; open(); nameField.forceActiveFocus()
        }
        title:updating?"重命名会话":"新建专项会话"
        ColumnLayout {
            width:parent.width; spacing:Theme.gap
            TextField { id:nameField; objectName:"sessionName"; Layout.fillWidth:true; placeholderText:"会话名称"; maximumLength:120; onAccepted:if(save.enabled)save.click() }
            RowLayout {
                Item { Layout.fillWidth:true }
                Button { id:save; highlighted:true; enabled:!!nameField.text.trim() && (!manage.updating || nameField.text!==manage.original); text:manage.updating?"保存名称":"开始聊天"; onClicked:{manage.close();hub.send(manage.updating?"rename":"new-session",{id:manage.identity,title:nameField.text})} }
            }
        }
    }
}
