import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GridLayout {
    id:field
    property string title:""
    property string help:""
    property bool stacked:false
    Layout.fillWidth:true; columnSpacing:14; rowSpacing:5
    columns:stacked || width<420?1:2
    ColumnLayout {
        Layout.fillWidth:true; Layout.minimumWidth:90; spacing:3
        Caption { text:field.title; font.weight:Font.Medium }
        Caption { visible:!!text; text:field.help; muted:true }
    }
}
