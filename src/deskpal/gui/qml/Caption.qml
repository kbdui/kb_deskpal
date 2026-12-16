import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Label {
    property bool muted: false
    property bool heading: false
    color: muted ? Theme.muted : Theme.ink
    font.pixelSize: heading ? 19 : muted ? 13 : 14
    font.weight: heading ? Font.DemiBold : Font.Normal
    textFormat: Text.PlainText
    wrapMode: Text.Wrap
    Layout.fillWidth: true
}
