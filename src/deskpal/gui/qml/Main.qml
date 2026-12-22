import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: hub
    implicitWidth: 1080; implicitHeight: 740
    color: Theme.base
    property string mode: ""
    property string route: "chat"
    property string setting: "role"
    property string lifecycle: ""
    property string status: ""
    property var prefs: ({})
    property var images: ({})
    property var chat: ({})
    property var dataSets: ({})
    property var roleDraft:null
    function pref(key,value) {send("preference",{key,value})}
    property var feedback: ({})
    property var service: ({})
    property int serial: 0
    readonly property bool pet: mode === "pet"
    readonly property bool work: mode === "main" || pet
    readonly property var pages: [["chat","聊天","\ue8bd"],["plans","安排","\ue787"],["activity","主动行为","\ue945"],["memory","记忆","\ue82d"],["plugins","工具与插件","\ue74c"]]
    palette.window: Theme.base
    palette.windowText: Theme.ink
    palette.text: Theme.ink
    palette.buttonText: Theme.ink
    palette.button: Theme.canvas
    palette.base: Theme.base
    palette.highlight: Theme.accent
    palette.accent: Theme.dark ? "#615bc8" : Theme.accent
    palette.placeholderText: Theme.muted
    palette.highlightedText: Theme.dark ? "#161523" : "white"
    signal result(string kind, var value)
    function send(name,args={}) { desktop.send(name,args) }
    function load(key) { send("load",{key}) }
    function go(page,section="") {
        if (page !== route) desktop.flush()
        if (section) setting=section
        route=page
        send("route",{page,setting})
    }
    function toast(text) { tip.text=text||""; timeout.restart() }
    function confirm(title,body,callback) { dialog.title=title; detail.text=body; dialog.callback=callback; dialog.open() }
    function info(title,body) { confirm(title,body,null) }
    function receive(key,d) {
        switch(key) {
        case "init":
            lifecycle=d.lifecycle; prefs=d.prefs||{}; mode=d.mode; break
        case "chat": chat=d; break
        case "route": go(d.page,d.setting); break
        case "state": lifecycle=d.state; status=d.text||""; break
        case "prefs": prefs=d; break
        case "image": images=Object.assign({},images,{[d.key]:d.url}); break
        case "schedule-detail": info(d.title||"安排",desktop.date(d.start_at||d.due_at||"")+(d.end_at?"  至  "+desktop.date(d.end_at):"")+(d.reminder_at?"\n提醒 · "+desktop.date(d.reminder_at):"")); break
        case "toast": toast(d); break
        case "settings-feedback": feedback=d; if (d.text) toast(d.text); break
        case "service": service=d; break
        case "clear":
            dialog.close(); dialog.callback=null; detail.clear(); dialog.title=""
            uploadView.close(); uploadView.file={}; preview.close(); preview.url=""; roleDraft=null; service={}; feedback={}
            dataSets={}; images={}; chat={}; toast(""); break
        case "upload-preview": uploadView.file=d; uploadView.open(); break
        case "asset-preview": preview.url=d.url; preview.open(); break
        case "data":
            if(d.key==="role" && d.saved)roleDraft=null
            if (!d.request) dataSets=Object.assign({},dataSets,{[d.key]:d.value})
            if (d.value._error) toast(d.value._error.message || "读取失败")
            break
        }
        result(key,d)
    }
    onPrefsChanged: { Theme.mode=prefs.theme||"auto"; Theme.compact=prefs.density==="compact" }
    Dialog {
        id:uploadView; objectName:"uploadPreview"; parent:Overlay.overlay; anchors.centerIn:parent; modal:true
        property var file:({})
        title:"附件预览"; width:Math.min(860,hub.width-32); height:Math.min(720,hub.height-40)
        standardButtons:Dialog.Close
        onClosed:file=({})
        contentItem:ColumnLayout {
            Caption { text:uploadView.file.name||""; maximumLineCount:2; elide:Text.ElideMiddle }
            Image { visible:!!uploadView.file.url; Layout.fillWidth:true; Layout.fillHeight:true
                cache:false; fillMode:Image.PreserveAspectFit; source:uploadView.file.url||""; asynchronous:true }
            ScrollView { visible:!uploadView.file.url; Layout.fillWidth:true; Layout.fillHeight:true; contentWidth:availableWidth
                TextArea { readOnly:true; textFormat:TextEdit.PlainText; wrapMode:TextEdit.Wrap; selectByMouse:true; text:uploadView.file.text||"" }
            }
        }
    }
    Dialog {
        id:preview; parent:Overlay.overlay; anchors.centerIn:parent; modal:true
        title:"预览图片"; property string url:""
        standardButtons:Dialog.Save|Dialog.Cancel
        contentItem:Item { implicitWidth:Math.min(320,hub.width-90); implicitHeight:Math.min(320,hub.height-160); Image { anchors.fill:parent; source:preview.url; fillMode:Image.PreserveAspectFit } }
        onAccepted:hub.send("asset-save")
        onRejected:hub.send("asset-discard")
        onClosed:url=""
    }
    Connections {
        target: desktop
        function onUpdate(kind,payload) { hub.receive(kind,payload) }
    }
    RowLayout {
        anchors.fill: parent; spacing: 0
        Rectangle {
            id: rail
            visible: hub.mode==="main"
            readonly property bool small: hub.width<930
            Layout.preferredWidth: small?62:184
            Layout.fillHeight: true
            color: Theme.canvas
            ColumnLayout {
                anchors.fill: parent; anchors.margins: 8; spacing: 5
                RowLayout {
                    Layout.margins: 6; Layout.bottomMargin: 18
                    Image { source: "../assets/deskpal.ico"; sourceSize: Qt.size(32,32); Layout.preferredWidth: 32; Layout.preferredHeight: 32 }
                    Caption { visible: !rail.small; heading:true; text:"Deskpal" }
                }
                Repeater {
                    model: hub.pages
                    NavItem { required property var modelData; glyph:modelData[2]; text:modelData[1]; compact:rail.small; selected:hub.route===modelData[0]; onClicked:hub.go(modelData[0]) }
                }
                Item { Layout.fillHeight:true }
                NavItem { text:"设置"; glyph:"\ue713"; compact:rail.small; selected:hub.route==="settings"; onClicked:hub.go("settings") }
            }
        }
        ColumnLayout {
            Layout.fillWidth:true; Layout.fillHeight:true; spacing:0
            Caption { text:hub.status; padding:8; visible:!!text; color:Theme.accent }
            Chat { visible:hub.work && hub.route==="chat"; Layout.fillHeight:true; Layout.fillWidth:true }
            Loader {
                Layout.fillHeight:true; Layout.fillWidth:true
                visible:active
                active:!!hub.mode && (!hub.work || hub.route!=="chat")
                source: !hub.work?"Service.qml":hub.route==="settings"?"Settings.qml":"Browser.qml"
                onLoaded: if (item.refresh) item.refresh()
            }
        }
    }
    Dialog {
        id: dialog; objectName:"confirmation"
        property var callback
        anchors.centerIn: Overlay.overlay; parent:Overlay.overlay; modal:true
        width:Math.min(510,hub.width-28)
        standardButtons: callback?Dialog.Ok|Dialog.Cancel:Dialog.Close
        onAccepted: if(callback) callback()
        contentItem: ScrollView {
            implicitHeight:Math.min(hub.height*0.6,detail.implicitHeight)
            contentWidth:availableWidth
            TextArea { id:detail; readOnly:true; wrapMode:TextEdit.Wrap; selectByMouse:true; textFormat:TextEdit.PlainText }
        }
    }
    Rectangle {
        anchors.bottom:parent.bottom; anchors.horizontalCenter:parent.horizontalCenter; anchors.bottomMargin:10
        width:Math.min(hub.width-24,tip.implicitWidth+30); height:tip.implicitHeight+18
        visible:!!tip.text; color:Theme.ink; radius:Theme.radius
        Caption { id:tip; objectName:"toast"; width:parent.width-24; color:Theme.base; anchors.centerIn:parent }
        Timer { id:timeout; interval:4500; onTriggered:tip.text="" }
    }
}
