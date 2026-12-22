pragma Singleton
import QtQuick
QtObject {
    property string mode: "system"
    readonly property bool dark: mode === "dark" || (mode !== "light" && Qt.styleHints.colorScheme === Qt.Dark)
    readonly property color base: dark ? "#202124" : "#ffffff"
    readonly property color canvas: dark ? "#191a1d" : "#f5f6f9"
    readonly property color line: dark ? "#3c3e44" : "#e2e5ec"
    readonly property color ink: dark ? "#f2f3f6" : "#20232d"
    readonly property color muted: dark ? "#b4b7c1" : "#61687a"
    readonly property color accent: dark ? "#b2acff" : "#534dc8"
    readonly property color tint: dark ? "#383654" : "#ecebfd"
    readonly property color danger: dark ? "#ffaaa7" : "#b42c3a"
    readonly property int radius: 7
    property bool compact:false
    readonly property int gap: compact?7:12
    function describe(obj,level=0) {
        if(obj===null || obj===undefined) return ""
        if(typeof obj==="boolean") return obj?"是":"否"
        if(typeof obj==="string" && obj.startsWith("{")) {
            try { let v=JSON.parse(obj); if(v.type==="memory_evidence") return v.content } catch(e) {}
        }
        if(typeof obj!=="object") return String(obj)
        if(level>8) return desktop.details(obj)
        let names={content:"内容",path:"路径",query:"查找",limit:"数量上限",title:"标题",name:"名称",reason:"原因",description:"说明",start_at:"开始",end_at:"结束",due_at:"时间",text:"正文",items:"结果",message:"消息",value:"值",success:"成功",
                   input_path:"输入文件",code:"代码",stdout:"打印结果",bytes_written:"写入字节数",
                   sections:"章节",heading:"小标题",chart:"图表",format:"文件格式",kind:"类型",y_label:"纵轴说明",
                   sheet:"工作表",sheet_count:"工作表数",sheets:"工作表",cell_range:"区域",cell:"单元格",row:"行号",first_row:"首行",bookmarks:"书签",
                   block:"段落位置",level:"层级",block_count:"正文块数",section:"章节编号",table:"表格",page:"页码",end_page:"结束页",page_count:"总页数",
                   filter_range:"含表头的筛选区域",header_preview:"表头预览",state:"状态",truncated:"范围受限",
                   pages_without_text:"无文字页",mode:"阅读方式",preview:"预览",matches:"匹配项",snippet:"原文摘录",line:"行号",files:"文件",
                   next_offset:"续读位置",offset:"起始位置",total_chars:"总字符数",types:"数据类型",values:"单元格值",note:"说明",more:"还有匹配项",
                   section_count:"章节数",chart_count:"图表数",table_count:"表格数",transform:"转换代码",csv_text:"表格数据",
                   upload_name:"本轮附件",x:"横轴",y:"数据系列",rows:"数据行数",columns:"列统计",series:"系列",
                   min:"最小值",max:"最大值",mean:"均值",median:"中位数",population_stddev:"总体标准差",
                   missing:"空值",distinct:"不同值",numeric_count:"有效数值",pearson_r:"相关系数",transformed:"已转换"}
        if(Array.isArray(obj)) return obj.map((x,i)=>(i+1)+". "+describe(x,level+1)).join("\n")
        return Object.entries(obj).map(([k,v])=>(names[k]||k)+" · "+describe(v,level+1)).join("\n")
    }
    function status(s) {
        return ({Created:"排队中", Planning:"正在规划", Running:"进行中", Waiting:"待确认",
            NeedsReview:"待复核", AwaitingInput:"待补充", Paused:"已暂停", Completed:"已完成",
            Failed:"未完成", Cancelled:"已取消", Uncertain:"结果待核实", Succeeded:"已完成",
            Started:"执行中", Prepared:"待执行", archived:"已归档", deleted:"已遗忘",
            due:"已到期", upcoming:"即将到来", pending:"等待中", scheduled:"已安排",
            accepted:"已采用", candidate:"待确认", disputed:"待确认"})[s] || s || ""
    }
}
