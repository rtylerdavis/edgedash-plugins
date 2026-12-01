import QtQuick
import QtQuick.Layouts
import EdgeDash

/*
 * Seerr: the latest requests with poster, title, who asked and where each
 * stands, and two chips at the top that switch between all of them and the
 * ones waiting for approval. A pending request has an Approve button and a
 * decline button; declining asks first, since it cannot be taken back here.
 *
 * The rows are a ListModel patched in place, so the poll every thirty
 * seconds does not reset the scrolling or reload the posters.
 */
Item {
    id: root
    property var theme
    readonly property var moduleNames: ["seerr"]
    property var options: ({})
    property bool compact: false
    /** The window's question dialog: confirm.ask(text, button, dangerous, callback). */
    property var confirm: null

    property var payload: null
    /** "all" or "pending"; starts where the layout says. */
    property string filter: options && options.start_filter === "pending" ? "pending" : "all"
    property string rowsKey: ""
    /** request id -> "approve" or "decline" while the command is under way. */
    property var busy: ({})
    property string failure: ""

    readonly property bool ready: payload !== null && payload.available === true
    readonly property bool stale: ready && payload.stale === true
    readonly property int pendingCount: ready ? (payload.pending || []).length : 0
    readonly property string message: {
        if (!payload) return tr("connecting")
        if (payload.reason === "not_configured") return tr("not_configured")
        if (payload.available !== true) {
            if (payload.reason === "auth") return tr("auth_failed")
            return tr("unreachable").replace("{reason}", payload.error || "")
        }
        return ""
    }

    function tr(key) { return bridge.tr("widget.seerr." + key) }

    /** Opens a request's page in the desktop's browser; only web addresses. */
    function openLink(link) {
        if (/^https?:\/\//.test(link)) Qt.openUrlExternally(link)
    }

    function ago(ts) {
        if (!ts) return ""
        var s = Math.max(0, Math.floor(Date.now() / 1000 - ts))
        if (s < 60) return tr("just_now")
        if (s < 3600) return tr("ago").replace("{t}", Math.floor(s / 60) + "m")
        if (s < 86400) return tr("ago").replace("{t}", Math.floor(s / 3600) + "h")
        return tr("ago").replace("{t}", Math.floor(s / 86400) + "d")
    }
    function duration(s) {
        if (!(s >= 0)) return ""
        s = Math.round(s)
        if (s < 3600) return Math.max(1, Math.round(s / 60)) + "m"
        if (s < 86400) return Math.floor(s / 3600) + "h " + Math.floor(s % 3600 / 60) + "m"
        return Math.floor(s / 86400) + "d " + Math.floor(s % 86400 / 3600) + "h"
    }
    function tone(state) {
        if (state === "pending") return Ui.warn
        if (state === "available" || state === "completed") return Ui.ok
        if (state === "declined" || state === "failed" || state === "deleted" || state === "blocklisted") return Ui.bad
        if (state === "partial") return Ui.accent2
        return Ui.accent
    }

    // -- data ----------------------------------------------------------------

    ListModel { id: rows }

    function row(r) {
        var what = r.type === "tv" ? tr("tv") : tr("movie")
        if (r.type === "tv" && r.seasons && r.seasons.length)
            what += " · " + (r.seasons.length === 1 ? tr("season").replace("{n}", r.seasons[0])
                                                    : tr("seasons").replace("{n}", r.seasons.length))
        if (r.is4k) what += " · 4K"
        return {
            "requestId": Number(r.id),
            "title": String(r.title),
            "year": String(r.year || ""),
            "poster": String(r.poster || ""),
            "kind": String(r.type),
            "what": what,
            "who": String(r.requested_by || ""),
            "created": Number(r.created || 0),
            "state": String(r.state),
            "progress": r.progress === null || r.progress === undefined ? -1 : Number(r.progress),
            "eta": r.eta === null || r.eta === undefined ? -1 : Number(r.eta),
            "link": String(r.link || "")
        }
    }

    function rebuild() {
        var list = !ready ? [] : (filter === "pending" ? payload.pending : payload.requests) || []
        var next = list.map(row)
        var key = filter + "|" + next.map(function (r) { return r.requestId + ":" + r.state }).join("|")
        if (key !== rowsKey) {
            rows.clear()
            for (var i = 0; i < next.length; i++) rows.append(next[i])
            rowsKey = key
        } else {
            for (var j = 0; j < next.length; j++)
                for (var field in next[j]) rows.setProperty(j, field, next[j][field])
        }
        // A request that left "pending" is no longer busy. A copy, not the
        // same object: reassigning the object it already holds would not
        // tell the bindings anything changed.
        var held = Object.assign({}, busy), changed = false
        for (var id in held) {
            var still = (payload && payload.pending || []).some(function (r) { return String(r.id) === id })
            if (!still) { delete held[id]; changed = true }
        }
        if (changed) busy = held
    }

    function receive(module, data) {
        payload = data
        rebuild()
    }

    onFilterChanged: rebuild()

    function act(action, requestId, title) {
        var go = function () {
            var held = Object.assign({}, busy)
            held[String(requestId)] = action
            busy = held
            failure = ""
            var xhr = new XMLHttpRequest()
            xhr.open("POST", bridge.api + "/api/modules/seerr/command/" + action)
            xhr.setRequestHeader("Content-Type", "application/json")
            xhr.onreadystatechange = function () {
                if (xhr.readyState !== XMLHttpRequest.DONE) return
                var answer = {}
                try { answer = JSON.parse(xhr.responseText) } catch (e) { answer = {} }
                if (answer.ok !== true) {
                    var b = Object.assign({}, busy)
                    delete b[String(requestId)]
                    busy = b
                    failure = answer.error || answer.detail || ("HTTP " + xhr.status)
                    clearFailure.restart()
                }
            }
            xhr.send(JSON.stringify({ id: requestId }))
        }
        if (action === "decline" && confirm)
            confirm.ask(tr("decline_question").replace("{title}", title), tr("decline"), true,
                        function (yes) { if (yes) go() })
        else
            go()
    }

    Timer { id: clearFailure; interval: 5000; onTriggered: root.failure = "" }

    property int minute: 0
    Timer { interval: 60000; repeat: true; running: root.visible; onTriggered: root.minute++ }

    // -- view ------------------------------------------------------------------

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        RowLayout {
            Layout.fillWidth: true
            Layout.bottomMargin: Style.headingBottom
            spacing: 8

            Heading {
                theme: root.theme
                label: root.tr("title")
                Layout.fillWidth: true
            }
            Text {
                visible: root.stale
                text: root.tr("offline")
                color: Ui.warn
                font.pixelSize: Style.subSize
                font.family: Ui.font
            }
            Chip {
                visible: root.ready
                label: root.tr("all")
                on: root.filter === "all"
                onTapped: root.filter = "all"
            }
            Chip {
                visible: root.ready
                label: root.pendingCount > 0 ? root.tr("pending_n").replace("{n}", root.pendingCount)
                                             : root.tr("pending")
                on: root.filter === "pending"
                onTapped: root.filter = "pending"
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

        Text {
            visible: root.ready && rows.count === 0
            text: root.filter === "pending" ? root.tr("none_pending") : root.tr("none")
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

            delegate: Rectangle {
                id: entry
                required property int requestId
                required property string title
                required property string year
                required property string poster
                required property string kind
                required property string what
                required property string who
                required property real created
                required property string state
                required property real progress
                required property real eta
                required property string link
                readonly property string working: root.busy[String(requestId)] || ""
                readonly property bool isPending: state === "pending"

                width: list.width
                height: root.compact ? 56 : 78
                radius: Ui.corner
                color: openPress.pressed ? Ui.pressed : Ui.surface
                border.width: 1
                border.color: isPending ? Qt.alpha(Ui.warn, 0.45) : Ui.border

                // A tap on the row opens it in Seerr, in the browser. Behind
                // everything else, so Approve and decline keep their taps.
                MouseArea {
                    id: openPress
                    anchors.fill: parent
                    enabled: entry.link !== ""
                    onClicked: root.openLink(entry.link)
                }

                // Download progress along the bottom edge
                Rectangle {
                    visible: entry.progress >= 0
                    anchors.left: parent.left
                    anchors.bottom: parent.bottom
                    anchors.leftMargin: 1
                    anchors.bottomMargin: 1
                    height: 3
                    radius: 1.5
                    width: (parent.width - 2) * Math.max(0, entry.progress) / 100
                    color: Ui.accent
                }

                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 8
                    anchors.rightMargin: 10
                    spacing: 12

                    // The poster, or the kind of thing it is until it loads
                    Rectangle {
                        visible: !root.compact
                        implicitWidth: 44
                        implicitHeight: 66
                        radius: 4
                        color: Ui.track
                        clip: true
                        Glyph {
                            anchors.centerIn: parent
                            visible: cover.status !== Image.Ready
                            name: entry.kind === "tv" ? "device-tv" : "movie"
                            tint: Ui.muted
                            size: 20
                        }
                        Image {
                            id: cover
                            anchors.fill: parent
                            source: root.compact ? "" : entry.poster
                            sourceSize: Qt.size(88, 132)
                            fillMode: Image.PreserveAspectCrop
                            asynchronous: true
                        }
                    }

                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        spacing: 3
                        Text {
                            Layout.fillWidth: true
                            text: entry.year ? entry.title + "  (" + entry.year + ")" : entry.title
                            color: Ui.fg
                            font.pixelSize: 16
                            font.weight: Font.Medium
                            font.family: Ui.font
                            elide: Text.ElideRight
                        }
                        Text {
                            Layout.fillWidth: true
                            text: {
                                var parts = [entry.what]
                                if (entry.who) parts.push(root.tr("by").replace("{who}", entry.who))
                                var when = (root.minute, root.ago(entry.created))
                                if (when) parts.push(when)
                                return parts.join("  ·  ")
                            }
                            color: Ui.muted
                            font.pixelSize: 13
                            font.family: Ui.font
                            elide: Text.ElideRight
                        }
                    }

                    // Where it stands
                    Rectangle {
                        visible: !entry.isPending || entry.working !== ""
                        implicitWidth: pill.implicitWidth + 20
                        implicitHeight: 26
                        radius: Ui.pill(height)
                        color: Qt.alpha(entry.working !== "" ? Ui.muted : root.tone(entry.state), 0.16)
                        Text {
                            id: pill
                            anchors.centerIn: parent
                            text: {
                                if (entry.working === "approve") return root.tr("approving")
                                if (entry.working === "decline") return root.tr("declining")
                                var label = root.tr("state." + entry.state)
                                if (label.indexOf("widget.seerr.") === 0) label = entry.state
                                if (entry.state === "downloading" && entry.progress >= 0) {
                                    label += " " + Math.floor(entry.progress) + "%"
                                    var left = root.duration(entry.eta)
                                    if (left) label += "  " + left
                                }
                                return label
                            }
                            color: entry.working !== "" ? Ui.muted : root.tone(entry.state)
                            font.pixelSize: 13
                            font.weight: Font.DemiBold
                            font.family: Ui.font
                        }
                    }

                    // Waiting for a decision: approve, or decline after asking
                    IconButton {
                        visible: entry.isPending && entry.working === "" && !root.stale
                        icon: "x"
                        tint: Ui.bad
                        onTapped: root.act("decline", entry.requestId, entry.title)
                    }
                    ActionButton {
                        visible: entry.isPending && entry.working === "" && !root.stale
                        label: root.tr("approve")
                        icon: "check"
                        filled: true
                        fill: Ui.ok
                        onTapped: root.act("approve", entry.requestId, entry.title)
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
