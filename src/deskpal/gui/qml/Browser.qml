import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: browser
    readonly property string page:hub.route
    readonly property var config:({
        plans:[["upcoming","近期安排"],["ongoing","进行中"],["completed","已完成"]],
        activity:[["pending","待处理"],["recent","近期记录"],["topics","持续主题"],["pursuits","自主目标"]],
        memory:[["facts","事实与偏好"],["episodes","共同经历"],["buffer","待确认的理解"]],
        plugins:[["tools","能力目录"],["plugins","插件"]]
    })
    readonly property var tabs:config[page]||[]
    objectName:"browser"
    property int tabIndex:0
    readonly property string tab:tabs[tabIndex]?.[0]||""
    readonly property string key:page==="plugins"?tab:page
    property int offset:0
    property int token:0
    property bool loading:false
    property var resultSet:({})
    property string currentId:""
    property string category:"all"
    property string plugin:"all"
    property var expandedGroups:({})
    property bool narrowDetail:false
    property bool ready:false
    readonly property bool narrow:width<670
    readonly property var providers:hub.dataSets.plugins?.items||[]
    readonly property var rows:key==="plugins"?providers:(resultSet.items||[])
    readonly property var selected:rows.find(v=>v.id===currentId)||rows[0]||{}
    readonly property int limit:key==="tools"?50:12
    readonly property var kinds:({chat:"主动联系",reflection:"自主思考",review:"后台复查",work:"持续工作",topic:"持续主题"})
    readonly property var stages:({blocked:"待复核", pending:"待检查", running:"进行中", paused:"已暂停", done:"检查完成",message:"已发消息",quiet:"保持安静",no_message:"已检查", failed:"未完成", needs_review:"待核实", expired:"已过期",invalidated:"来源已失效",ended:"已结束",cancelled:"已取消"})
    readonly property var states:({ready:"可运行",disabled:"已停用",paused:"已暂停",quiet:"免打扰中",model_unavailable:"等待模型就绪"})
    function title(r) { return r.draft?.content||r.content||r.title||r.name||r.request||r.label||"未命名" }
    function time(r) { return desktop.date(r.start_at||r.due_at||r.updated_at||r.recorded_at||r.created_at||"") }
    function hint(r) {
        if(r.category==="pursuit") {
            let state=({active:"进行中",paused:r.user_paused?"你已暂停":"角色已暂停",completed:"已完成",abandoned:"已结束"})[r.status]
            if(r.running)return "正在执行"
            return state+" · "+(r.due_at?"下次行动 "+time(r):"更新于 "+time(r))
        }
        if(r.category==="topic")return (r.origin==="character"?"角色兴趣":"用户委托")+" · "+(r.status==="active"?"关注中":stages[r.status])
        if(r.category==="work")return "第 "+r.stage+" 阶段 · "+(r.status==="pending"?"等待续办":stages[r.status])+"  "+time(r)
        if(key==="plugins") return (r.tool_ids||[]).length+" 项工具"
        let state=page==="activity"?(kinds[r.category]+" · "+(r.memory_updated?"已更新记忆":stages[r.status]||"待检查")):
            tab==="upcoming"?(r.source==="timer"?"计时器":"日程"):Theme.status(r.status)
        return [state,time(r)].filter(Boolean).join("  ")
    }
    function refresh() {
        ready=true; delay.stop(); tabIndex=0; category="all"; plugin="all"; search.clear()
        if(page==="plugins") hub.load("plugins")
        fetch(0,true)
    }
    function fetch(from,reset=false) {
        if(!tabs.length || !ready) return
        delay.stop()
        if(reset) { currentId=""; narrowDetail=false; resultSet={}; offset=0 }
        if(key==="plugins") { loading=false; hub.load("workspace"); hub.load("plugins"); return }
        token=++hub.serial; loading=true
        pendingOffset=from
        hub.send("load",{key,offset:from,limit,request:token,tab,category,query:search.text,group:plugin})
    }
    property int pendingOffset:0
    onPageChanged:if(ready && tabs.length) Qt.callLater(refresh)
    Connections {
        target:hub
        function onLifecycleChanged() { if(hub.lifecycle==="Ready") browser.refresh() }
        function onResult(kind,d) {
            if(kind==="clear") { browser.resultSet={}; browser.expandedGroups={}; browser.currentId=""; search.clear(); pluginDialog.close(); browser.token=0; return }
            if(kind==="activity-changed" && browser.page==="activity") browser.fetch(browser.offset)
            if(kind==="tool") hub.info(d.display_name||d.name||"工具", (d.summary||d.description||"")+"\n\n"+(["按需使用","需要授权","需要额外确认"][d.permission_level]||"依工具配置决定")+"\n"+(d.parameter_fields||[]).map(p=>(p.label||p.name)+" · "+(p.required?"必填":"可选")).join("\n"))
            if(kind==="plugin") {
                if(d._error || d.command_error) hub.toast(d.command_error||"插件读取失败")
                else { pluginDialog.payload=d; pluginDialog.open() }
            }
            if(kind!=="data" || d.request!==browser.token || d.key!==browser.key) return
            browser.loading=false
            if(d.value._error) return
            if(browser.offset!==browser.pendingOffset)catalog.positionViewAtBeginning()
            browser.resultSet=d.value
            browser.offset=browser.pendingOffset
            if(!browser.rows.length && browser.offset>0) browser.fetch(0,true)
        }
    }
    spacing:Theme.gap
    anchors.fill:parent; anchors.margins:parent?Math.min(parent.width*0.04,26):0
    RowLayout {
        Caption { heading:true; text:hub.pages.find(p=>p[0]===browser.page)?.[1]||"" }
        Button { text:"返回列表"; visible:browser.narrow && browser.narrowDetail; onClicked:browser.narrowDetail=false }
        Button { text:"刷新"; flat:true; enabled:!browser.loading; onClicked:browser.fetch(browser.offset) }
    }
    Flow {
        Layout.fillWidth:true; spacing:5
        Repeater {
            model:browser.tabs
            Button { required property int index; required property var modelData; text:modelData[1]; flat:!highlighted; highlighted:index===browser.tabIndex
                onClicked:{ browser.tabIndex=index; browser.fetch(0,true) } }
        }
        ComboBox {
            visible:browser.page==="activity" && ["pending","recent"].includes(browser.tab); model:["全部","持续工作","主动联系","自主思考","后台复查"]
            currentIndex:["all","work","chat","reflection","review"].indexOf(browser.category)
            onActivated:i=>{ browser.category=["all","work","chat","reflection","review"][i];browser.fetch(0,true) }
        }
        ComboBox {
            visible:browser.key==="tools"; model:["全部插件",...browser.providers.map(v=>v.name)]
            currentIndex:browser.providers.findIndex(v=>v.id===browser.plugin)+1
            onActivated:i=>{ browser.plugin=i?browser.providers[i-1].id:"all";browser.fetch(0,true) }
        }
    }
    Caption {
        visible:browser.page==="activity" && !!text; muted:true
        text:Object.entries(browser.resultSet.conditions||{}).map(([k,v])=>browser.kinds[k]+" · "+(browser.states[v]||v)).join("      ")
    }
    TextField {
        id:search; visible:browser.page==="memory"; Layout.fillWidth:true
        placeholderText:"查找记忆"; maximumLength:200
        onTextEdited:{ browser.token=0; if(!inputMethodComposing) delay.restart() }
        onInputMethodComposingChanged:if(inputMethodComposing) delay.stop(); else delay.restart()
        Timer { id:delay; interval:250; onTriggered:if(browser.page==="memory") browser.fetch(0,true) }
    }
    Item {
        Layout.fillHeight:true; Layout.fillWidth:true
        Caption { anchors.centerIn:parent; visible:!browser.rows.length; text:browser.loading?"正在读取…":browser.tab==="pursuits"?"角色还没有形成自主目标":"暂无匹配的记录"; muted:true }
        RowLayout {
            anchors.fill:parent; visible:browser.key!=="tools" && !!browser.rows.length; spacing:16
            ListView {
                id:catalog; visible:!browser.narrow || !browser.narrowDetail
                Layout.preferredWidth:Math.min(355,browser.width*0.39); Layout.fillWidth:browser.narrow; Layout.fillHeight:true
                model:browser.key==="tools"?[]:browser.rows
                ScrollBar.vertical:ScrollBar {}
                clip:true; spacing:5
                delegate:NavItem {
                    required property var modelData
                    width:catalog.width-10; text:browser.title(modelData); hint:browser.hint(modelData)
                    selected:browser.selected.id===modelData.id
                    onClicked:{ browser.currentId=modelData.id; browser.narrowDetail=true; details.contentItem.contentY=0 }
                }
            }
            ScrollView {
                id:details
                visible:!browser.narrow || browser.narrowDetail
                Layout.fillWidth:true; Layout.fillHeight:true
                contentWidth:availableWidth; clip:true
                Panel {
                    width:details.availableWidth-10; color:Theme.canvas
                    Caption { text:browser.title(browser.selected); heading:browser.page!=="memory" }
                    Caption { text:browser.hint(browser.selected); muted:true }
                    Caption { text:browser.selected.description||browser.selected.note||browser.selected.result?.final_response||""; visible:!!text }
                    Repeater {
                        model:browser.selected.tool_summary||[]
                        Caption { required property var modelData; text:modelData.name+" · "+modelData.calls+" 次" }
                    }
                    Repeater {
                        model:browser.facts(browser.selected)
                        Caption { required property var modelData; text:modelData[0]+"\n"+modelData[1] }
                    }
                    Workspace { visible:browser.key==="plugins" && ["workspace","screen"].includes(browser.selected.id) }
                    Flow {
                        Layout.fillWidth:true; spacing:6
                        Repeater {
                            model:browser.operations(browser.selected)
                            Button {
                                required property var modelData; text:modelData[0]
                                onClicked:{
                                    let id=browser.selected.id, action=modelData[1]
                                    let revision=browser.selected.revision
                                    if(action==="pursuit-end")hub.confirm("结束自主目标","将停止「"+browser.selected.title+"」的后续行动。已有作品保留，结束后无法恢复该目标。",()=>hub.send(action,{id,revision}))
                                    else if(action.startsWith("pursuit-"))hub.send(action,{id,revision})
                                    else if(action==="activity-stop" && browser.selected.category==="work")hub.confirm("停止续办","后续阶段将不再执行，已完成的操作会保留。",()=>hub.send(action,{id}))
                                    else if(action==="activity-stop")hub.confirm("停止周期跟进","停止后不再安排后续周期。",()=>hub.send(action,{id}))
                                    else if(action==="view-pursuit") {
                                        let goalId=browser.selected.pursuit_id
                                        browser.tabIndex=browser.tabs.findIndex(t=>t[0]==="pursuits")
                                        browser.fetch(0,true); browser.currentId=goalId
                                    }
                                    else if(action==="tools") {browser.plugin=id;browser.tabIndex=0;browser.fetch(0,true)}
                                    else hub.send(action,{id,tab:browser.tab})
                                }
                            }
                        }
                    }
                }
            }
        }
        ScrollView {
            id:tools; anchors.fill:parent; visible:browser.key==="tools"; clip:true; contentWidth:availableWidth
            ColumnLayout {
                width:tools.availableWidth-12
                Repeater {
                    model:browser.key==="tools"?[...new Set(browser.rows.map(v=>v.plugin_id))]:[]
                    Panel {
                        id:toolGroup
                        required property var modelData
                        readonly property bool expanded:!!browser.expandedGroups[modelData]
                        readonly property var members:browser.rows.filter(v=>v.plugin_id===modelData)
                        NavItem { text:(toolGroup.expanded?"⌄   ":"›   ")+(browser.providers.find(v=>v.id===toolGroup.modelData)?.name||"其他能力")+"   ·   "+toolGroup.members.length; objectName:"group-"+toolGroup.modelData; onClicked:browser.expandedGroups=Object.assign({},browser.expandedGroups,{[toolGroup.modelData]:!toolGroup.expanded}) }
                        Repeater {
                            model:toolGroup.expanded?toolGroup.members:[]
                            NavItem { required property var modelData; text:modelData.display_name||modelData.name; onClicked:hub.send("tool",{id:modelData.id}) }
                        }
                    }
                }
            }
        }
    }
    RowLayout {
        visible:browser.key!=="plugins"
        Button { text:"上一页"; enabled:!browser.loading && browser.offset>0; onClicked:browser.fetch(Math.max(0,browser.offset-browser.limit),true) }
        Caption { horizontalAlignment:Text.AlignHCenter; text:"第 "+(1+Math.floor(browser.offset/browser.limit))+" 页"; muted:true }
        Button { text:"下一页"; enabled:!browser.loading && !!(browser.resultSet.has_more||browser.resultSet.next_cursor); onClicked:browser.fetch(browser.offset+browser.limit,true) }
    }
    function facts(r) {
        if(r.category==="pursuit")return [["为什么想做",r.motivation],["完成条件",r.success_criteria],
            ["最近进展",r.progress],["阶段进展",r.stage_progress],["最近决定",r.decision_reason],["完成依据",r.completion?[r.completion.status,r.completion.tool,r.completion.path].filter(Boolean).join(" · "):""],["已发起行动",r.runs+" 次"],
            ["创作目录",r.workspace_changed?"工作区已更换，原作品仍在原目录中":r.creation_dir],
            ["下一步",r.status==="active"?r.next_action:""],["行动时间",r.status==="active"&&!r.due_at&&!r.running?"暂无排期，可在自主思考时重新评估":""]].filter(v=>v[1])
        if(r.category==="topic")return [["关注原因",r.motivation],["当前理解",r.understanding],["进展",r.progress],
            ["仍在思考",r.question],["下一步设想",r.next_action],["已安排续想",desktop.date(r.due_at||"")]].filter(v=>v[1])
        if(r.category==="work")return [["来源",r.work_origin],["关联主题",r.topic],["验收条件",r.criteria],
            ["上一阶段进展",r.progress],["上一阶段回执",r.receipt_count+" 项"],["未完成原因",r.failure_reason],
            ["已发送",r.message?.text]].filter(v=>v[1])
        let labels={user_message:"聊天",tool_result:"执行结果",manual:"手动保存",conversation:"聊天",character_reflection:"角色自主思考",plugin_experience:"插件分享"}
        return [["结束",desktop.date(r.end_at||"")],["提醒",desktop.date(r.reminder_at||"")],["原因",r.reason||r.draft?.reason],
            ["待确认",r.draft?.uncertainty],["最晚归档",desktop.date(r.draft?.archive_after||"")],
            ["来源",labels[r.source?.origin]],["原文",r.draft?.quote||r.source?.content],
            ["周期",r.repeat_hours?"每隔 "+r.repeat_hours+" 小时":""],["未完成原因",r.failure_reason],
            ["预计重试",desktop.date(r.retry_at||"")],
            ["已发送",r.message?.text],["事件源",r.event_sources?.map(v=>v.name||v.id||v).join("、")]].filter(v=>v[1])
    }
    function operations(r) {
        if(r.category==="pursuit")return ["active","paused"].includes(r.status)?
            [r.status==="active"?["暂停目标","pursuit-pause"]:["恢复目标","pursuit-resume"],["结束目标","pursuit-end"]]:[]
        if(page==="plans")return [[tab==="upcoming"?"在聊天中调整":"查看原会话","plan-chat"]]
        if(page==="memory")return r.source?.session_id?[["查看来源聊天","memory-chat"]]:[]
        if(page==="activity")return [[r.pursuit_id&&r.status==="pending"&&"查看自主目标","view-pursuit"],[r.source&&"来源聊天","activity-source"],[r.message&&"已发消息","activity-message"],[r.stop_status&&(r.category==="work"?"停止续办":"停止周期跟进"),"activity-stop"],[r.adjustable&&"在聊天中调整","activity-adjust"]].filter(v=>v[0])
        return [[r.page_title,"plugin-page"],["查看工具","tools"]].filter(v=>v[0])
    }
    Dialog {
        id:pluginDialog; property var payload:({})
        title:payload.title||"插件"; parent:Overlay.overlay; anchors.centerIn:parent; modal:true
        width:Math.min(540,hub.width-24); standardButtons:Dialog.Close
        contentItem:ScrollView {
            id:pluginBody; implicitHeight:Math.min(hub.height*0.6,inner.implicitHeight); contentWidth:availableWidth
            ColumnLayout {
                id:inner; width:pluginBody.availableWidth
                Repeater {
                    model:pluginDialog.payload.switches||[]
                    Switch { required property var modelData; text:modelData.label; checked:modelData.value; onClicked:hub.send("plugin-option",{id:pluginDialog.payload.plugin_id,key:modelData.key,revision:modelData.revision,value:checked}) }
                }
                Repeater {
                    model:pluginDialog.payload.rows||[]
                    Caption { required property var modelData; text:modelData.title+" · "+desktop.date(modelData.occurred_at||"")+"\n"+(modelData.text||"") }
                }
            }
        }
    }
}
