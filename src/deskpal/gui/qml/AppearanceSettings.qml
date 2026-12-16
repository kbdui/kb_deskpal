import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id:appearance
    readonly property var slots:["pet","pet_thinking","pet_focused","pet_pleased","pet_alert"]
    spacing:Theme.gap
    Component.onCompleted:hub.send("pet-slot",{key:"pet"})
    Panel {
        SettingRow { title:"显示桌宠"; Switch { checked:!!hub.prefs.pet_visible; onClicked:hub.pref("pet_visible",checked) } }
        SettingRow { title:"表情槽位"; ComboBox { id:face; model:["普通","思考","专注","愉悦","提示"]; onActivated:i=>hub.send("pet-slot",{key:appearance.slots[i]}) } }
        AssetField { slotKey:appearance.slots[face.currentIndex]||"pet"; title:"桌宠形象 · "+face.currentText }
        Caption { muted:true; text:"每个表情单独选择一张图片，按角色独立保存。建议 1∶1 的 1024 × 1024 透明 PNG，主体居中并留边。也支持 JPEG。单张最多 5 MiB、单边 2048 像素，不能全透明。五张合计最多 800 万像素、20 MiB。" }
        SettingRow { title:"大小 · "+Math.round(scale.value)+"%"
            Slider { id:scale; from:60; to:160; value:(hub.prefs.pet_scale||1)*100; stepSize:5; wheelEnabled:false; onPressedChanged:if(!pressed) hub.pref("pet_scale",Math.round(value)); Keys.onReleased:hub.pref("pet_scale",Math.round(value)) }
        }
        SettingRow { title:"桌宠置顶"; Switch { checked:!!hub.prefs.pet_on_top; onClicked:hub.pref("pet_on_top",checked) } }
        SettingRow { title:"桌宠聊天"; Button { text:"预览小窗"; onClicked:hub.send("pet") } }
    }
    Panel {
        SettingRow {
            title:"开机自启动"; help:"登录 Windows 后在后台运行"
            Switch { enabled:!!hub.dataSets.startup?.supported; checked:!!hub.dataSets.startup?.enabled; onClicked:hub.pref("start_at_login",checked) }
        }
        SettingRow { title:"主题"; ComboBox { model:["跟随系统","浅色","深色"]; currentIndex:Math.max(0,["auto","light","dark"].indexOf(hub.prefs.theme)); onActivated:i=>hub.pref("theme",["auto","light","dark"][i]) } }
        SettingRow { title:"内容间距"; ComboBox { model:["舒适","紧凑"]; currentIndex:hub.prefs.density==="compact"?1:0; onActivated:i=>hub.pref("density",i?"compact":"comfortable") } }
    }
}
