import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id:role
    readonly property var roles:hub.dataSets.role_profiles||{}
    readonly property var people:roles.profiles||[]
    readonly property var snapshot:hub.dataSets.role||{}
    spacing:Theme.gap
    Panel {
        SettingRow {
            title:"当前角色"; help:"角色档案各自独立"
            RowLayout {
                ComboBox {
                    id:person; objectName:"activeRole"
                    Layout.maximumWidth:150
                    model:role.people.map(p=>p.name); currentIndex:role.people.findIndex(p=>p.id===role.roles.selected_id)
                    onActivated:i=>{
                        let selected=role.people[i]
                        currentIndex=Qt.binding(()=>role.people.findIndex(p=>p.id===role.roles.selected_id))
                        if(selected.id!==role.roles.selected_id)hub.send("role-switch",{id:selected.id})
                    }
                }
                Button { text:"管理"; onClicked:{manager.name=""; manager.open()} }
            }
        }
        Repeater {
            model:[["character_display_name","角色的名字","Deskpal"],["user_display_name","如何称呼你","你"]]
            SettingRow {
                required property var modelData
                title:modelData[1]
                TextField { Layout.preferredWidth:185; text:hub.prefs[modelData[0]]||modelData[2]; maximumLength:40; onEditingFinished:if(text!==(hub.prefs[modelData[0]]||modelData[2]))hub.pref(modelData[0],text.trim()) }
            }
        }
    }
    Panel {
        GridLayout {
            columns:width<475?1:2; Layout.fillWidth:true
            AssetField { slotKey:"role"; title:"角色头像"; Layout.fillWidth:true }
            AssetField { slotKey:"user"; title:"我的头像"; Layout.fillWidth:true }
        }
    }
    Panel {
        RowLayout {
            Caption { text:"角色卡"; font.bold:true }
            Button { text:"重新读取"; flat:true; onClicked:{hub.roleDraft=null;hub.send("role-reverted");hub.load("role")} }
        }
        ScrollView {
            Layout.fillWidth:true; Layout.preferredHeight:200
            TextArea {
                id:card; enabled:!!role.snapshot.character_card; textFormat:TextEdit.PlainText; wrapMode:TextEdit.Wrap; selectByMouse:true
                text:hub.roleDraft??role.snapshot.character_card?.text??""
                onTextEdited:{ if(hub.roleDraft===null)hub.send("role-dirty");hub.roleDraft=text }
            }
        }
        Button { text:"保存角色卡"; highlighted:true; enabled:card.enabled && !!card.text.trim(); onClicked:hub.send("save-card",{text:card.text}) }
    }
    Panel {
        visible:!!role.snapshot.self_model
        Caption { text:"自我认知档案"; font.bold:true }
        Caption { text:role.snapshot.self_model?.content||"" }
        Caption { text:role.snapshot.self_model?.reason||""; muted:true }
    }
    Panel {
        visible:!!role.snapshot.self_understanding?.length
        Caption { text:"对自己的理解"; font.bold:true }
        Repeater {
            model:role.snapshot.self_understanding||[]
            ColumnLayout {
                required property var modelData
                Layout.fillWidth:true
                Caption { text:modelData.content }
                Caption { muted:true; visible:!!text; text:modelData.uncertainty||"" }
            }
        }
    }
    Panel {
        Caption { text:"个人倾向与相处约定"; font.bold:true }
        Caption { visible:!(role.snapshot.habits||[]).some(h=>h.category!=="self_model"); muted:true; text:"还没有形成长期习惯。" }
        Repeater {
            model:(role.snapshot.habits||[]).filter(h=>h.category!=="self_model")
            ColumnLayout {
                required property var modelData
                Layout.fillWidth:true
                Caption { text:modelData.content }
                Caption { muted:true; text:[({value:"价值取向",interest:"个人兴趣",practice:"行为习惯",preference:"用户偏好",agreement:"双方约定"})[modelData.category]||(modelData.nature==="explicit"?"用户偏好":"早期记录"),modelData.uncertainty].filter(Boolean).join(" · ") }
            }
        }
    }
    Panel {
        Caption { text:"当前情绪"; font.bold:true }
        Caption { visible:!(role.snapshot.emotion_events||[]).length; muted:true; text:"目前没有需要保留的情绪状态。" }
        Repeater {
            model:role.snapshot.emotion_events||[]
            ColumnLayout {
                required property var modelData
                Layout.fillWidth:true
                Caption { text:modelData.description_intensity }
                Caption { muted:true; text:[modelData.reason_sources,modelData.time_scope].filter(Boolean).join(" · ") }
            }
        }
    }
    Dialog {
        id:manager; objectName:"manageRole"; parent:Overlay.overlay; anchors.centerIn:parent; modal:true; title:"管理角色"
        property alias name:nickname.text
        width:Math.min(hub.width-20,460)
        ColumnLayout {
            width:parent.width
            ComboBox { id:target; Layout.fillWidth:true; model:role.people.map(p=>p.name); currentIndex:person.currentIndex }
            TextField { id:nickname; Layout.fillWidth:true; maximumLength:120; placeholderText:"输入新的角色名称" }
            Flow {
                Layout.fillWidth:true; spacing:6
                Button { text:"新建角色"; enabled:!!nickname.text.trim(); onClicked:{manager.close();hub.send("role-create",{name:nickname.text})} }
                Button { text:"重命名"; enabled:!!nickname.text.trim() && target.currentIndex>=0; onClicked:{ manager.close();hub.send("role-rename",{name:nickname.text,id:role.people[target.currentIndex].id})} }
                Button { text:"删除"; enabled:target.currentIndex>=0 && role.people[target.currentIndex]?.id!==role.roles.selected_id
                    onClicked:{let entry=role.people[target.currentIndex]; manager.close(); hub.confirm("删除角色","永久删除「"+entry.name+"」的全部角色数据？",()=>hub.send("role-delete",{id:entry.id,confirmed:"on"}))} }
            }
        }
    }
}
