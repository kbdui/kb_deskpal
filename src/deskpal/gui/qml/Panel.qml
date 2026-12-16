import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    default property alias elements: box.data
    property alias spacing: box.spacing
    property int inset: 14
    implicitHeight: box.implicitHeight + inset * 2
    Layout.fillWidth: true
    radius: Theme.radius
    color: Theme.base
    border.color: Theme.line
    ColumnLayout {
        id: box
        x: parent.inset; y: x
        width: Math.max(0,parent.width - 2*x)
        spacing: Theme.gap
    }
}
