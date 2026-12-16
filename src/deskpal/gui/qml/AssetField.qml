import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id:asset
    required property string slotKey
    required property string title
    RowLayout {
        Image {
            Layout.preferredWidth:58; Layout.preferredHeight:58; fillMode:Image.PreserveAspectFit
            source:hub.images[asset.slotKey]||(asset.slotKey==="user"?"../assets/avatars/user-dog.png":asset.slotKey==="role"?"../assets/avatars/deskpal-cat.png":"")
        }
        Caption { text:asset.title }
    }
    RowLayout {
        Button { text:"选择图片"; onClicked:hub.send("asset-pick",{key:asset.slotKey}) }
        Button { text:"恢复默认"; flat:true; onClicked:hub.send("asset-reset",{key:asset.slotKey}) }
    }
}
