import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id:connection
    required property var config
    signal testRequested()
    property string saveTitle:"保存并应用"
    property bool allowSave:!!keyField.text.trim() && !config.credential_locked
    signal saveRequested(string value)
    spacing:Theme.gap
    Layout.fillWidth:true
    function clear() { keyField.clear() }
    onVisibleChanged:if(!visible) clear()

    SettingRow {
        title:"DeepSeek"
        help:connection.config.model||""
        Label {
            objectName:"modelStatus"
            text:!connection.config.revision?"读取中…":connection.config.offline?"离线演示":
                 connection.config.unsupported?"需要重新配置":connection.config.configured?"已配置":"未配置"
            color:connection.config.configured?Theme.accent:Theme.muted
        }
    }
    Caption {
        visible:!!connection.config.unsupported
        text:"旧连接已停用，原密钥不会用于 DeepSeek。请输入新的 DeepSeek API 密钥。"
    }
    SettingRow {
        title:"API 密钥"
        help:connection.config.credential_locked?"由环境配置管理，请先移除连接覆盖设置再修改。":
             connection.config.credential_source==="environment"?"正在使用环境变量。保存新密钥后将改用 Windows 凭据管理器。":
             "保存在本机的 Windows 凭据管理器中。"
        TextField {
            id:keyField; objectName:"modelSecret"; enabled:!connection.config.credential_locked
            echoMode:TextInput.Password; maximumLength:1280
            placeholderText:connection.config.configured?"输入新密钥以替换":"DeepSeek API Key"
            Layout.preferredWidth:210
        }
    }
    RowLayout {
        Layout.alignment:Qt.AlignRight
        Button {
            text:"测试连接"
            enabled:!!connection.config.configured && keyField.text.length===0
            onClicked:hub.confirm("测试 DeepSeek 连接","将向当前连接发送一条固定短句，可能产生少量费用。不会发送聊天记录或记忆。",()=>connection.testRequested())
        }
        Button {
            text:connection.saveTitle; highlighted:true; enabled:connection.allowSave
            onClicked:{
                let value=keyField.text.trim()
                connection.clear()
                connection.saveRequested(value)
            }
        }
    }
}
