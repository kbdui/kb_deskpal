import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ItemDelegate {
    id: control
    property string glyph: ""
    property string hint: ""
    property bool compact: false
    property bool selected: false
    implicitHeight: hint && !compact ? 66 : 42
    Layout.fillWidth: true
    Accessible.name: text
    ToolTip.visible: hovered && (compact || title.truncated)
    ToolTip.delay: 600
    ToolTip.text: text
    background: Rectangle {
        radius: Theme.radius
        color: control.selected ? Theme.tint : control.hovered || control.activeFocus ? Theme.line : "transparent"
        Rectangle { width: 3; height: 18; anchors.verticalCenter: parent.verticalCenter; color: Theme.accent; radius: 2; visible: control.selected }
    }
    contentItem: RowLayout {
        spacing: Theme.gap
        Label { visible: !!text; text: control.glyph; font.family: desktop.icons; font.pixelSize: 17; color: title.color; horizontalAlignment: Text.AlignHCenter; Layout.minimumWidth: 22 }
        ColumnLayout {
            visible: !control.compact
            Layout.fillWidth: true
            Label { id: title; text: control.text; color: control.selected ? Theme.accent : Theme.ink; textFormat: Text.PlainText; elide: Text.ElideRight; Layout.fillWidth: true; font.pixelSize: 14; font.bold: control.selected }
            Label { visible: !!text; text: control.hint; color: Theme.muted; textFormat: Text.PlainText; elide: Text.ElideRight; Layout.fillWidth: true; font.pixelSize: 12 }
        }
    }
}
