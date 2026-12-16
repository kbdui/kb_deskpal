import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    property bool mine:false
    implicitWidth:30; implicitHeight:30; radius:width/2; color:"#eceef6"
    Image { anchors.fill:parent; anchors.margins:3; fillMode:Image.PreserveAspectFit
        source: (parent.mine?hub.images.user:hub.images.role) || (parent.mine?"../assets/avatars/user-dog.png":"../assets/avatars/deskpal-cat.png") }
}
