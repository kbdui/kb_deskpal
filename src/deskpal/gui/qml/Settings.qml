import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

RowLayout {
    id:preferences
    anchors.fill:parent
    anchors.margins: parent?Math.min(parent.width*0.035,26):0
    property var sections:[["role","角色","\ue77b"],["model","模型连接","\ue839"],["appearance","桌宠与外观","\ue790"],["notifications","通知","\uea8f"],["proactive","主动行为","\ue945"],["mobile","手机访问","\ue8ea"],["data","数据与隐私","\ue72e"]]
    readonly property int current:Math.max(0,sections.findIndex(r=>r[0]===hub.setting))
    readonly property bool compact:width<760
    function refresh() {
        scroll.contentItem.contentY=0
        if(hub.route!=="settings")return
        if(hub.lifecycle!=="Ready") return
        let keys={role:["role","role_profiles"],model:["model_connection"],appearance:["startup"],notifications:["policy"],proactive:["reflection","settings"],mobile:["mobile"],data:["role_profiles"]}
        for(let key of keys[hub.setting]||[]) hub.load(key)
    }
    Connections {
        target:hub
        function onSettingChanged() { preferences.refresh() }
        function onLifecycleChanged() { if(hub.lifecycle==="Ready")preferences.refresh() }
    }
    ColumnLayout {
        visible:!preferences.compact
        Layout.preferredWidth:164; Layout.fillHeight:true
        Caption { text:"设置"; heading:true; Layout.bottomMargin:16 }
        Repeater {
            model:preferences.sections
            NavItem { required property var modelData; glyph:modelData[2]; text:modelData[1]; selected:hub.setting===modelData[0]; onClicked:hub.go("settings",modelData[0]) }
        }
        Item { Layout.fillHeight:true }
    }
    ColumnLayout {
        Layout.fillWidth:true; Layout.fillHeight:true; spacing:18
        ComboBox {
            visible:preferences.compact; model:preferences.sections.map(r=>r[1]); currentIndex:preferences.current
            onActivated:i=>hub.go("settings",preferences.sections[i][0])
        }
        ScrollView {
            id:scroll
            clip:true; contentWidth:availableWidth
            Layout.fillWidth:true; Layout.fillHeight:true
            ColumnLayout {
                width:Math.min(760,scroll.availableWidth-24)
                x:Math.max(0,(scroll.availableWidth-width)/2); spacing:18
                Caption { visible:!preferences.compact; text:preferences.sections[preferences.current][1]; heading:true }
                Caption { text:hub.feedback.setting===hub.setting?(hub.feedback.text||""):""; visible:!!text; color:hub.feedback.error?Theme.danger:Theme.accent }
                Loader {
                    id:section; Layout.fillWidth:true
                    enabled:!hub.feedback.busy
                    source:hub.setting==="role"?"RoleSettings.qml":hub.setting==="mobile"?"MobileSettings.qml":hub.setting==="appearance"?"AppearanceSettings.qml":"GeneralSettings.qml"
                }
            }
        }
    }
}
