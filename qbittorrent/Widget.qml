import QtQuick
import QtQuick.Layouts
import EdgeDash

/*
 * qBittorrent, built like the SABnzbd tile: state, speeds and the one
 * button at the top, the speed curves under it, one row per torrent. Four
 * chips pick what the rows show: downloading, seeding, stalled or errored,
 * and all, each with its count.
 *
 * The button switches qBittorrent's alternative speed limits, the usual
 * "slow down" for a torrent client; pausing everything would also stop the
 * seeding.
 *
 * Rows live in a ListModel patched in place, so a frame every two seconds
 * moves the bars without rebuilding the list or its scrolling.
 */
Item {
    id: root
    property var theme
    readonly property var moduleNames: ["qbittorrent"]
    property var options: ({})
    property bool compact: false

    property var payload: null
    /** downloading, seeding, problems or all; starts where the layout says. */
    property string filter: options && options.start_filter ? String(options.start_filter) : "downloading"
    property string rowsKey: ""
    property bool sending: false
    property string failure: ""

    readonly property bool ready: payload !== null && payload.available === true
    readonly property bool stale: ready && payload.stale === true
    readonly property string message: {
        if (!payload) return tr("connecting")
        if (payload.available !== true) {
            if (payload.reason === "auth") return tr("auth_failed")
            return tr("unreachable").replace("{reason}", payload.error || "")
        }
        return ""
    }
    readonly property var filters: ["downloading", "seeding", "problems", "all"]

    function tr(key) { return bridge.tr("widget.qbittorrent." + key) }

    // -- formatting ----------------------------------------------------------

    function size(bytes) {
        if (!(bytes > 0)) return "0 MB"
        var mb = bytes / 1048576
        if (mb >= 1048576) return (mb / 1048576).toFixed(2) + " TB"
        if (mb >= 1024) return (mb / 1024).toFixed(mb >= 10240 ? 1 : 2) + " GB"
        return Math.round(mb) + " MB"
    }
    function rate(bps) {
        if (bps >= 1048576) return (bps / 1048576).toFixed(1) + " MB/s"
        if (bps >= 1024) return Math.round(bps / 1024) + " kB/s"
        return Math.round(bps) + " B/s"
    }
    function duration(s) {
        if (s === null || s === undefined || s < 0) return ""
        if (s < 60) return s + "s"
        if (s < 3600) return Math.floor(s / 60) + "m " + (s % 60 < 10 ? "0" : "") + (s % 60) + "s"
        if (s < 86400) {
            var m = Math.floor(s % 3600 / 60)
            return Math.floor(s / 3600) + "h " + (m < 10 ? "0" : "") + m + "m"
        }
        return Math.floor(s / 86400) + "d " + Math.floor(s % 86400 / 3600) + "h"
    }
    function tone(state) {
        if (state === "downloading" || state === "forcedDL") return Ui.accent
        if (state === "uploading" || state === "forcedUP") return Ui.ok
        if (state === "error" || state === "missingFiles") return Ui.bad
        if (state === "stalledDL" || state === "unknown") return Ui.warn
        if (state === "metaDL" || state === "forcedMetaDL" || state.indexOf("checking") === 0
            || state === "allocating" || state === "moving") return Ui.accent2
        return Ui.muted
    }
    function stateText(state) {
        var text = bridge.tr("widget.qbittorrent.state." + state)
        return text.indexOf("widget.qbittorrent.") === 0 ? state : text
    }
    function glyph(state, group) {
        if (state === "error" || state === "missingFiles" || state === "stalledDL") return "alert-triangle"
        if (state.indexOf("stopped") === 0 || state.indexOf("paused") === 0) return "player-stop"
        return group === "seeding" ? "upload" : "download"
    }

    // -- data ----------------------------------------------------------------

    ListModel { id: rows }

    function row(t) {
        return {
            "torrentId": String(t.id), "name": String(t.name), "state": String(t.state),
            "group": String(t.group), "percent": Number(t.percent || 0), "down": Number(t.down || 0),
            "up": Number(t.up || 0), "eta": t.eta === null || t.eta === undefined ? -1 : Number(t.eta),
            "size": Number(t.size || 0), "done": Number(t.done || 0), "ratio": Number(t.ratio || 0),
            "seeds": Number(t.seeds || 0), "peers": Number(t.peers || 0)
        }
    }

    function rebuild() {
        var next = []
        if (ready) {
            var ids = (payload.lists || {})[filter] || []
            var all = payload.torrents || {}
            for (var i = 0; i < ids.length; i++) if (all[ids[i]]) next.push(row(all[ids[i]]))
        }
        // The same torrents in the same order: patch. Anything else: rebuild.
        var key = filter + "|" + next.map(function (r) { return r.torrentId }).join("|")
        if (key !== rowsKey) {
            rows.clear()
            for (var n = 0; n < next.length; n++) rows.append(next[n])
            rowsKey = key
            list.positionViewAtBeginning()
        } else {
            for (var m = 0; m < next.length; m++)
                for (var field in next[m]) rows.setProperty(m, field, next[m][field])
        }
    }

    function receive(module, data) {
        payload = data
        rebuild()
    }

    onFilterChanged: rebuild()

    function toggleAltSpeed() {
        if (!ready || sending) return
        sending = true
        failure = ""
        var xhr = new XMLHttpRequest()
        xhr.open("POST", bridge.api + "/api/modules/qbittorrent/command/alt_speed")
        xhr.setRequestHeader("Content-Type", "application/json")
        xhr.onreadystatechange = function () {
            if (xhr.readyState !== XMLHttpRequest.DONE) return
            sending = false
            var answer = {}
            try { answer = JSON.parse(xhr.responseText) } catch (e) { answer = {} }
            if (answer.ok !== true) {
                failure = answer.error || answer.detail || ("HTTP " + xhr.status)
                clearFailure.restart()
            }
        }
        xhr.send("{}")
    }

    Timer { id: clearFailure; interval: 4000; onTriggered: root.failure = "" }

    // -- view ------------------------------------------------------------------

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        RowLayout {
            Layout.fillWidth: true
            Layout.bottomMargin: Style.headingBottom
            spacing: 10

            Heading {
                theme: root.theme
                label: root.tr("title")
                Layout.fillWidth: true
            }
            // Activity, or a connection problem when there is one
            Rectangle {
                visible: root.ready
                // Guarded: the pill exists before the first frame arrives.
                readonly property string word: !root.ready ? "idle" : root.stale ? "offline"
                    : root.payload.connection !== "connected" ? root.payload.connection
                    : root.payload.activity
                readonly property color toneColor: word === "downloading" ? Ui.accent
                    : word === "seeding" ? Ui.ok
                    : word === "idle" ? Ui.muted
                    : word === "disconnected" ? Ui.bad : Ui.warn
                implicitWidth: stateLabel.implicitWidth + 20
                implicitHeight: 26
                radius: Ui.pill(height)
                color: Qt.alpha(toneColor, 0.16)
                Text {
                    id: stateLabel
                    anchors.centerIn: parent
                    text: root.tr("activity." + parent.word)
                    color: parent.toneColor
                    font.pixelSize: 13
                    font.weight: Font.DemiBold
                    font.family: Ui.font
                }
            }
            Text {
                visible: root.ready
                text: root.ready ? "↓ " + root.rate(root.payload.down) : ""
                color: Ui.accent
                font.pixelSize: 20
                font.weight: Font.Medium
                font.family: root.theme ? root.theme["font-mono"] : "monospace"
            }
            Text {
                visible: root.ready
                text: root.ready ? "↑ " + root.rate(root.payload.up) : ""
                color: Ui.accent2
                font.pixelSize: 20
                font.weight: Font.Medium
                font.family: root.theme ? root.theme["font-mono"] : "monospace"
            }
            IconButton {
                visible: root.ready && !root.stale
                icon: "gauge"
                tint: root.ready && root.payload.alt_speed ? Ui.warn : Ui.fg
                on: root.sending || (root.ready && root.payload.alt_speed)
                onTapped: root.toggleAltSpeed()
            }
        }

        Text {
            visible: root.message !== ""
            text: root.message
            color: Ui.muted
            font.pixelSize: 18
            font.family: Ui.font
            wrapMode: Text.WordWrap
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            Layout.fillWidth: true
            Layout.fillHeight: true
        }

        // The filters, with their counts, and the free space
        RowLayout {
            visible: root.ready
            Layout.fillWidth: true
            Layout.bottomMargin: 8
            spacing: 8
            Repeater {
                model: root.filters
                Chip {
                    required property string modelData
                    label: root.tr("filter." + modelData) + "  " + (root.ready ? root.payload.counts[modelData] : 0)
                    on: root.filter === modelData
                    onTapped: root.filter = modelData
                }
            }
            Item { Layout.fillWidth: true }
            Text {
                visible: root.ready && root.payload.alt_speed
                text: root.tr("alt_speed_on")
                color: Ui.warn
                font.pixelSize: 13
                font.family: Ui.font
            }
            Text {
                visible: root.ready && root.payload.free > 0 && !root.compact
                text: root.ready ? root.tr("free").replace("{size}", root.size(root.payload.free)) : ""
                color: Ui.muted
                font.pixelSize: 13
                font.family: Ui.font
            }
        }

        // The speed curves: unloaded where there is no room for their labels
        Loader {
            active: root.ready && !root.compact && root.height >= 340
            visible: active
            Layout.fillWidth: true
            Layout.preferredHeight: active ? Math.min(130, Math.max(100, root.height * 0.28)) : 0
            Layout.bottomMargin: active ? 8 : 0
            sourceComponent: Chart {
                theme: root.theme
                gapMs: (root.payload && root.payload.interval ? root.payload.interval : 2) * 1000
                maxValue: {
                    var peak = 0
                    var a = root.payload ? root.payload.down_history || [] : []
                    var b = root.payload ? root.payload.up_history || [] : []
                    for (var i = 0; i < a.length; i++) if (a[i] > peak) peak = a[i]
                    for (var j = 0; j < b.length; j++) if (b[j] > peak) peak = b[j]
                    return Math.max(1048576, peak * 1.25)
                }
                tickFormat: root.rate
                series: [
                    { values: root.payload ? root.payload.down_history || [] : [], color: Ui.accent },
                    { values: root.payload ? root.payload.up_history || [] : [], color: Ui.accent2 }
                ]
            }
        }

        Text {
            visible: root.ready && rows.count === 0
            text: root.tr("empty." + root.filter)
            color: Ui.muted
            font.pixelSize: 18
            font.family: Ui.font
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            Layout.fillWidth: true
            Layout.fillHeight: true
        }

        ListView {
            id: list
            visible: root.ready && rows.count > 0
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: 6
            boundsBehavior: Flickable.StopAtBounds
            model: rows

            // A filter with more torrents than were sent says how many more.
            footer: Text {
                readonly property int more: root.ready ? root.payload.counts[root.filter] - rows.count : 0
                visible: more > 0
                width: list.width
                height: visible ? 36 : 0
                text: root.tr("more").replace("{n}", more)
                color: Ui.muted
                font.pixelSize: 13
                font.family: Ui.font
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
            }

            delegate: Rectangle {
                id: torrent
                required property string name
                required property string state
                required property string group
                required property real percent
                required property real down
                required property real up
                required property int eta
                required property real size
                required property real done
                required property real ratio
                required property int seeds
                required property int peers
                readonly property bool fetching: group === "downloading" || state === "stalledDL"
                readonly property color toneColor: root.tone(state)

                width: list.width
                height: 58
                radius: Ui.corner
                color: Ui.surface
                border.width: 1
                border.color: Ui.border

                // How far along, the way the SABnzbd rows show it
                Rectangle {
                    visible: torrent.fetching && torrent.percent > 0
                    anchors.left: parent.left
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    anchors.margins: 1
                    radius: Math.max(0, Ui.corner - 1)
                    width: Math.max(radius * 2, (parent.width - 2) * torrent.percent / 100)
                    color: Qt.alpha(torrent.toneColor, 0.12)
                }
                Rectangle {
                    visible: torrent.fetching
                    anchors.left: parent.left
                    anchors.bottom: parent.bottom
                    anchors.leftMargin: 1
                    anchors.bottomMargin: 1
                    height: 3
                    radius: 1.5
                    width: (parent.width - 2) * torrent.percent / 100
                    color: torrent.toneColor
                }

                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 12
                    anchors.rightMargin: 12
                    spacing: 12

                    Glyph {
                        name: root.glyph(torrent.state, torrent.group)
                        tint: torrent.toneColor
                        size: 20
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        spacing: 1
                        Text {
                            Layout.fillWidth: true
                            text: torrent.name
                            color: Ui.fg
                            font.pixelSize: 15
                            font.weight: torrent.down > 0 || torrent.up > 0 ? Font.Medium : Font.Normal
                            font.family: Ui.font
                            elide: Text.ElideMiddle
                        }
                        Text {
                            Layout.fillWidth: true
                            text: {
                                var parts = []
                                if (torrent.state === "metaDL" || torrent.state === "forcedMetaDL")
                                    parts.push(root.tr("fetching_metadata"))
                                else if (torrent.fetching)
                                    parts.push(root.size(torrent.done) + " / " + root.size(torrent.size))
                                else
                                    parts.push(root.size(torrent.size))
                                if (torrent.down > 0) parts.push("↓ " + root.rate(torrent.down))
                                if (torrent.up > 0) parts.push("↑ " + root.rate(torrent.up))
                                if (torrent.fetching)
                                    parts.push(root.tr(torrent.seeds === 1 ? "seed" : "seeds").replace("{n}", torrent.seeds))
                                else
                                    parts.push(root.tr("ratio").replace("{r}", torrent.ratio.toFixed(2)))
                                return parts.join("  ·  ")
                            }
                            color: Ui.muted
                            font.pixelSize: 13
                            font.family: Ui.font
                            elide: Text.ElideRight
                        }
                    }
                    Text {
                        visible: torrent.fetching
                        text: Math.floor(torrent.percent) + "%"
                        color: Ui.fg
                        font.pixelSize: 15
                        font.family: root.theme ? root.theme["font-mono"] : "monospace"
                    }
                    Text {
                        // Time left while it moves, otherwise where it stands.
                        text: torrent.group === "downloading" && torrent.down > 0 && torrent.eta >= 0
                              ? root.duration(torrent.eta) : root.stateText(torrent.state)
                        color: torrent.group === "downloading" && torrent.down > 0 ? Ui.fg : torrent.toneColor
                        font.pixelSize: 14
                        font.family: Ui.font
                        horizontalAlignment: Text.AlignRight
                        Layout.minimumWidth: 64
                    }
                }
            }
        }

        Text {
            visible: root.failure !== ""
            text: root.failure
            color: Ui.bad
            font.pixelSize: 14
            font.family: Ui.font
            elide: Text.ElideRight
            Layout.fillWidth: true
            Layout.topMargin: 4
        }
    }
}
