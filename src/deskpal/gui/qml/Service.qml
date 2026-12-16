import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ScrollView {
    id:svc
    anchors.fill:parent
    contentWidth:availableWidth; clip:true
    readonly property bool profiles:hub.mode==="profiles"
    readonly property var snapshot:hub.service.snapshot||{}
    readonly property var people:snapshot.profiles||[]
    readonly property var active:people.find(p=>p.id===chosen)||people.find(p=>p.id===snapshot.selected_id)||people[0]||{}
    property string chosen:""
    property var values:({})
    property string revision:""
    function update() {
        if(snapshot.revision && revision!==snapshot.revision) {
            revision=snapshot.revision
            values=Object.assign({request_use_default:true,data_dir:"",memory_mode:"automatic",embedding_provider:"disabled",model_cache_dir:""},snapshot.values||{})
        }
    }
    onSnapshotChanged:update()
    function ask(title,op) {hub.confirm(title,"确认后将执行「"+title+"」。",()=>hub.send(op,{confirmed:"on"}))}
    ColumnLayout {
        width:Math.min(730,svc.availableWidth-54); x:(svc.availableWidth-width)/2
        enabled:!hub.service.busy; spacing:16
        RowLayout {
            Layout.topMargin:22
            Caption { heading:true; text:svc.profiles?"角色档案":"模型连接与维护" }
            Button { text:"重新读取"; onClicked:{svc.revision="";connection.clear();hub.send("service-reload")} }
        }
        Caption { visible:!!text; color:Theme.accent; text:hub.service.message||"" }
        Repeater { model:svc.snapshot.issues||[]; Caption { required property var modelData; text:modelData.message||""; color:Theme.danger } }
        Panel {
            visible:svc.profiles
            Repeater {
                model:svc.people
                NavItem { required property var modelData; selected:modelData.id===svc.active.id; text:modelData.name; onClicked:svc.chosen=modelData.id }
            }
            TextField { id:nameField; Layout.fillWidth:true; maximumLength:120; placeholderText:hub.service.initialAction==="restore"?"先输入恢复后的角色名称，再选择导入备份":"输入角色名称" }
            Flow {
                Layout.fillWidth:true; spacing:8
                Button { text:"新建角色"; enabled:!!nameField.text.trim(); onClicked:hub.send("profile-create",{name:nameField.text}) }
                Button { text:"导入备份"; enabled:!!nameField.text.trim(); onClicked:hub.send("profile-restore",{name:nameField.text}) }
                Button { text:"重命名"; enabled:!!nameField.text.trim()&&!!svc.active.id; onClicked:hub.send("profile-rename",{id:svc.active.id,name:nameField.text}) }
                Button { text:"导出备份"; enabled:!!svc.active.id; onClicked:hub.send("profile-backup",{id:svc.active.id}) }
                Button { text:"删除"; enabled:!!svc.active.id && svc.active.id!==svc.snapshot.selected_id
                    onClicked:{let id=svc.active.id;hub.confirm("删除角色","永久删除「"+svc.active.name+"」以及档案中的所有数据？",()=>hub.send("profile-delete",{id,confirmed:"on"}))} }
            }
            RowLayout {
                Button { text:"模型与维护"; onClicked:hub.send("service-maintenance") }
                Item { Layout.fillWidth:true }
                Button { text:"进入工作台"; highlighted:true; enabled:!!(svc.snapshot.selected_id||svc.active.id); onClicked:svc.snapshot.selected_id?hub.send("resume-profile"):hub.send("profile-select",{id:svc.active.id}) }
            }
        }
        Panel {
            visible:!svc.profiles
            enabled:!!svc.revision
            ModelConnection {
                id:connection
                config:svc.snapshot.connection||{}
                onTestRequested:hub.send("test-connection",{confirmed:"on"})
                saveTitle:"保存配置"
                allowSave:!repair.visible||repair.checked
                onSaveRequested:value=>hub.send("save-connection",Object.assign({},svc.values,{
                    secret:value,confirm_repair:repair.checked?"on":"",request_use_default:String(svc.values.request_use_default)
                }))
            }
            Button { id:more; flat:true; checkable:true; text:checked?"收起选项":"数据与隐私选项" }
            ColumnLayout {
                visible:more.checked; spacing:Theme.gap
                Repeater {
                    model:[["data_dir","数据目录"],["model_cache_dir","模型缓存目录"]]
                    SettingRow {
                        required property var modelData
                        title:modelData[1]
                        TextField { text:String(svc.values[modelData[0]]??""); Layout.preferredWidth:240; onTextEdited:svc.values[modelData[0]]=text }
                    }
                }
                Repeater {
                    model:[["request_use_default","允许云端处理新增聊天",["true","false"],["允许","关闭"]],
                        ["memory_mode","记忆写入",["automatic","paused"],["自动学习","暂停"]],
                        ["embedding_provider","语义检索",["disabled","fastembed"],["关键词检索","本地语义检索"]]]
                    delegate:Choice {}
                }
                Button {
                    visible:connection.config.credential_source==="system_vault" && !connection.config.credential_locked
                    text:"移除已保存的密钥"
                    onClicked:hub.confirm("移除 API 密钥","移除后，聊天和主动行为将无法请求模型。",()=>{
                        connection.clear(); hub.send("save-connection",{remove:true})
                    })
                }
            }
            CheckBox { id:repair; visible:!!svc.snapshot.config_exists && svc.snapshot.config_valid===false; text:"确认重建损坏配置" }
        }
        Panel {
            visible:!svc.profiles
            Caption { text:"模型缓存与备份"; font.bold:true }
            Flow {
                Layout.fillWidth:true; spacing:8
                Button { text:"查看缓存"; onClicked:hub.send("cache-status") }
                Button { text:"校验"; onClicked:hub.send("cache-verify") }
                Button { text:"下载"; onClicked:svc.ask("下载模型缓存","cache-prepare") }
                Button { text:"清理"; enabled:!!hub.service.receipt?.revision; onClicked:svc.ask("清理本地模型缓存","cache-clear") }
                Button { text:"检查备份"; onClicked:hub.send("backup-inspect") }
                Button { text:"角色档案"; onClicked:hub.send("service-profiles") }
            }
        }
        Flow {
            Layout.fillWidth:true; Layout.bottomMargin:24; spacing:10
            Button { text:"返回工作台"; highlighted:true; visible:!svc.profiles; onClicked:hub.send("service-start") }
            Button { text:"操作详情"; visible:Object.keys(hub.service.receipt||{}).length>0; onClicked:hub.info("操作详情",desktop.details(hub.service.receipt)) }
            Button { text:"退出"; onClicked:hub.send("service-close") }
        }
    }
    component Choice:SettingRow {
        required property var modelData
        title:modelData[1]
        ComboBox {
            model:modelData[3]
            currentIndex:Math.max(0,modelData[2].indexOf(String(svc.values[modelData[0]])))
            onActivated:i=>svc.values[modelData[0]]=modelData[2][i]
        }
    }
}
