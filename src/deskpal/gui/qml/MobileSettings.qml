import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id:mobile
    readonly property var access:hub.dataSets.mobile||{}
    readonly property var config:access.configuration||{}
    readonly property var urls:(access.addresses||[]).filter(a=>!(config.bind==="0.0.0.0" && config.public_origin===a))
    readonly property var networks:urls.filter(a=>!a.startsWith("http://127.0.0.1:") && a!==config.public_origin)
    function command(operation,parameters={}) {hub.send("mobile",{operation:"mobile_"+operation,parameters})}
    spacing:Theme.gap
    Panel {
        Caption { text:mobile.access.enabled?"访问已开启":"访问已关闭"; color:Theme.accent }
        Caption { visible:!!text; text:mobile.access.error||""; color:Theme.danger }
        SettingRow { title:"连接范围"; help:"FRP 选仅本机，同一 Wi-Fi 直连选局域网"
            ComboBox { id:scope; objectName:"mobileScope"; model:["仅本机 / FRP","局域网"]; currentIndex:mobile.config.bind==="0.0.0.0"?1:0 }
        }
        SettingRow { title:"监听端口"; TextField { id:port; objectName:"mobilePort"; Layout.preferredWidth:140; text:String(mobile.config.port||8765); validator:IntValidator { bottom:1024; top:65535 } } }
        SettingRow { title:"公网 HTTPS 地址"; visible:scope.currentIndex===0
            TextField { id:origin; objectName:"mobileOrigin"; text:mobile.config.public_origin||""; placeholderText:"https://域名:端口"; Layout.preferredWidth:Math.min(mobile.width-34,240) }
        }
        Flow {
            Layout.fillWidth:true; spacing:6
            Button { text:"开启 / 应用配置"; highlighted:true; enabled:port.acceptableInput && !!mobile.access.configuration
                onClicked:mobile.command("enable",{bind:scope.currentIndex?"0.0.0.0":"127.0.0.1",port:parseInt(port.text,10),public_origin:origin.text.trim()}) }
            Button { text:"关闭访问"; enabled:!!mobile.access.enabled; onClicked:mobile.command("disable") }
        }
    }
    Panel {
        visible:!!mobile.access.enabled
        Caption { text:mobile.config.bind==="0.0.0.0"?"局域网候选地址 · 选择电脑 Wi-Fi 或以太网对应的地址":mobile.urls.includes(mobile.config.public_origin)?"公网 HTTPS · 保持 FRP 转发运行":"仅本机访问，手机需配置 FRP 或局域网" }
        Button {
            id:more; visible:mobile.config.bind==="0.0.0.0" && mobile.networks.length>1
            flat:true; checkable:true; text:(checked?"收起":"查看")+mobile.networks.length+" 个候选地址"
        }
        TextEdit {
            objectName:"accessUrls"
            visible:!more.visible || more.checked
            Layout.fillWidth:true; wrapMode:TextEdit.Wrap; selectByMouse:true; readOnly:true; color:Theme.accent
            text:mobile.config.bind==="0.0.0.0"?mobile.networks.join("\n"):(mobile.urls.includes(mobile.config.public_origin)?mobile.config.public_origin:mobile.urls[0])||""
        }
        Caption { visible:more.visible && more.checked; muted:true; text:"手机请勿使用 127.0.0.1，虚拟网卡地址可能无法直连。" }
        SettingRow { title:"连接新设备"; help:"配对码限用一次，五分钟内有效"
            Button { text:"生成配对码"; onClicked:mobile.command("pair") }
        }
        Caption { heading:true; text:String(mobile.access.pairing?.code||""); visible:!!text }
    }
    Panel {
        Caption { text:"已授权设备"; font.bold:true }
        Caption { visible:!mobile.access.devices?.length; text:"暂无授权设备"; muted:true }
        Repeater {
            model:mobile.access.devices||[]
            SettingRow {
                required property var modelData
                title:modelData.name; help:"有效至 "+new Date(modelData.expires*1000).toLocaleDateString()
                Button { text:"撤销访问"; onClicked:mobile.command("revoke",{id:modelData.id}) }
            }
        }
    }
    Panel {
        Caption { font.bold:true; text:"连接说明" }
        Caption { muted:true; text:"同一局域网下，在手机浏览器打开对应地址并输入配对码。VPN 或虚拟网卡地址可能无法直连。\n\n使用 Sakura FRP 时，隧道转发到 127.0.0.1 和这里的监听端口，启用自动 HTTPS。将实际分配的完整 HTTPS 域名及外部端口填入公网地址，并用同一地址访问。若出现 501 #83，检查自动 HTTPS 并重启隧道。" }
    }
}
