import QtQuick
import QtQuick.Layouts
import EdgeDash

/*
 * SABnzbd: the overall speed and state at the top with the pause button,
 * the speed curve under it, and one row per job: the downloads with their
 * progress and time left, then what is being verified or unpacked, then the
 * last few that finished or failed.
 *
 * The rows live in a ListModel that is patched in place, so a frame every
 * two seconds moves the bars without rebuilding the list or its scrolling.
 * Compact: the header and the downloads only.
 */
Item {
    id: root
    property var theme
    readonly property var moduleNames: ["sabnzbd"]
    property var options: ({})
    property bool compact: false

    property var payload: null
    property string rowsKey: ""
    property bool sending: false
    property string failure: ""

    readonly property bool ready: payload !== null && payload.available === true
    readonly property bool stale: ready && payload.stale === true
    readonly property string message: {
        if (!payload) return tr("connecting")
        if (payload.reason === "not_configured") return tr("not_configured")
        if (payload.available !== true) {
            if (payload.reason === "auth") return tr("auth_failed")
            return tr("unreachable").replace("{reason}", payload.error || "")
        }
        return ""
    }

    function tr(key) { return bridge.tr("widget.sabnzbd." + key) }

    // -- formatting ----------------------------------------------------------

    function size(mb) {
        if (!(mb > 0)) return "0 MB"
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
    function ago(ts) {
        if (!ts) return ""
        var s = Math.max(0, Math.floor(Date.now() / 1000 - ts))
        if (s < 60) return tr("just_now")
        if (s < 3600) return tr("ago").replace("{t}", Math.floor(s / 60) + "m")
        if (s < 86400) return tr("ago").replace("{t}", Math.floor(s / 3600) + "h")
        return tr("ago").replace("{t}", Math.floor(s / 86400) + "d")
    }
    /** The colour a status reads in. */
    function tone(status) {
        if (status === "Downloading") return Ui.accent
        if (status === "Completed") return Ui.ok
        if (status === "Failed") return Ui.bad
        if (status === "Paused" || status === "Waiting") return Ui.warn
        if (["Verifying", "Repairing", "Extracting", "Moving", "Running", "Fetching"].indexOf(status) >= 0)
            return Ui.accent2
        return Ui.muted
    }
    function statusText(status) {
        var key = "status." + status.toLowerCase()
        var text = bridge.tr("widget.sabnzbd." + key)
        return text.indexOf("widget.sabnzbd.") === 0 ? status : text
    }

    // -- data ----------------------------------------------------------------

    ListModel { id: rows }

    function row(kind, job) {
        return {
            "kind": kind,
            "jobId": String(job.id || job.name),
            "name": String(job.name),
            "status": String(job.status || ""),
            "percent": Number(job.percent || 0),
            "sizeMb": Number(job.size_mb || 0),
            "leftMb": Number(job.left_mb || 0),
            "eta": job.eta === null || job.eta === undefined ? -1 : Number(job.eta),
            "action": String(job.action || ""),
            "completed": Number(job.completed || 0),
            "error": String(job.error || "")
        }
    }

    function receive(module, data) {
        payload = data
        var next = []
        if (data && data.available === true) {
            var items = data.items || []
            for (var i = 0; i < items.length; i++) next.push(row("download", items[i]))
            if (!compact) {
                var work = data.processing || []
                for (var j = 0; j < work.length; j++) next.push(row("processing", work[j]))
                var done = data.finished || []
                for (var k = 0; k < done.length; k++) next.push(row("finished", done[k]))
            }
        }
        // Rebuilt only when the set of jobs or their kind changes; otherwise
        // the bars and times are patched where they are.
        var key = next.map(function (r) { return r.kind + ":" + r.jobId }).join("|")
        if (key !== rowsKey) {
            rows.clear()
            for (var n = 0; n < next.length; n++) rows.append(next[n])
            rowsKey = key
        } else {
            for (var m = 0; m < next.length; m++)
                for (var field in next[m]) rows.setProperty(m, field, next[m][field])
        }
    }

    function togglePause() {
        if (!ready || sending) return
        sending = true
        failure = ""
        var xhr = new XMLHttpRequest()
        xhr.open("POST", bridge.api + "/api/modules/sabnzbd/command/" + (payload.paused ? "resume" : "pause"))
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

    // -- delete ----------------------------------------------------------------

    /** The download slid open to show its delete button, "" for none. */
    property string openId: ""
    property bool armed: false
    property string deletingId: ""

    function toggleRow(jobId) {
        if (openId === jobId) { openId = ""; return }
        openId = jobId
        armed = false
        arming.restart()
        closing.restart()
    }

    function deleteJob(jobId) {
        deletingId = jobId
        failure = ""
        var xhr = new XMLHttpRequest()
        xhr.open("POST", bridge.api + "/api/modules/sabnzbd/command/delete")
        xhr.setRequestHeader("Content-Type", "application/json")
        xhr.onreadystatechange = function () {
            if (xhr.readyState !== XMLHttpRequest.DONE) return
            deletingId = ""
            openId = ""
            var answer = {}
            try { answer = JSON.parse(xhr.responseText) } catch (e) { answer = {} }
            if (answer.ok !== true) {
                failure = answer.error || answer.detail || ("HTTP " + xhr.status)
                clearFailure.restart()
            }
        }
        xhr.send(JSON.stringify({ id: jobId }))
    }

    Timer { id: arming; interval: 350; onTriggered: root.armed = true }
    // Left open, the row slides back by itself.
    Timer { id: closing; interval: 5000; onTriggered: if (root.deletingId === "") root.openId = "" }

    // "12m ago" moves on by itself, once a minute, while the page is on screen.
    property int minute: 0
    Timer {
        interval: 60000
        repeat: true
        running: root.visible
        onTriggered: root.minute++
    }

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
            // The state, as a pill
            Rectangle {
                visible: root.ready
                implicitWidth: stateText.implicitWidth + 20
                implicitHeight: 26
                radius: Ui.pill(height)
                color: Qt.alpha(root.stale ? Ui.warn : root.tone(root.payload ? root.payload.status : ""), 0.16)
                Text {
                    id: stateText
                    anchors.centerIn: parent
                    text: root.stale ? root.tr("offline") : root.statusText(root.payload ? root.payload.status : "")
                    color: root.stale ? Ui.warn : root.tone(root.payload ? root.payload.status : "")
                    font.pixelSize: 13
                    font.weight: Font.DemiBold
                    font.family: Ui.font
                }
            }
            Text {
                visible: root.ready && !root.payload.paused && root.payload.speed > 0
                text: root.ready ? root.rate(root.payload.speed) : ""
                color: Ui.accent
                font.pixelSize: 22
                font.weight: Font.Medium
                font.family: root.theme ? root.theme["font-mono"] : "monospace"
            }
            IconButton {
                visible: root.ready && !root.stale
                icon: root.ready && root.payload.paused ? "player-play" : "player-pause"
                tint: root.ready && root.payload.paused ? Ui.warn : Ui.fg
                on: root.sending
                onTapped: root.togglePause()
            }
        }

        // Setup, connection trouble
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

        // The totals: how many, how much left, how long
        Text {
            visible: root.ready && root.payload.count > 0
            Layout.fillWidth: true
            Layout.bottomMargin: 6
            text: {
                if (!root.ready) return ""
                var parts = [root.tr("in_queue").replace("{n}", root.payload.count),
                             root.tr("left").replace("{size}", root.size(root.payload.left_mb))]
                var eta = root.duration(root.payload.eta)
                if (eta !== "" && !root.payload.paused) parts.push(root.tr("eta").replace("{t}", eta))
                return parts.join("   ")
            }
            color: Ui.muted
            font.pixelSize: 15
            font.family: Ui.font
            elide: Text.ElideRight
        }

        // The speed curve: unloaded, not hidden, where there is no room for
        // it. Under about 100 pixels its five axis labels run into each other.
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
                    var peak = 0, list = root.payload ? root.payload.speeds || [] : []
                    for (var i = 0; i < list.length; i++) if (list[i] > peak) peak = list[i]
                    return Math.max(1048576, peak * 1.25)
                }
                tickFormat: root.rate
                series: [{ values: root.payload ? root.payload.speeds || [] : [], color: Ui.accent }]
            }
        }

        Text {
            visible: root.ready && rows.count === 0
            text: root.tr("idle")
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

            delegate: Item {
                id: job
                required property string jobId
                required property string kind
                required property string name
                required property string status
                required property real percent
                required property real sizeMb
                required property real leftMb
                required property int eta
                required property string action
                required property real completed
                required property string error
                readonly property bool downloading: kind === "download"
                readonly property color toneColor: root.tone(status)
                readonly property bool open: root.openId === jobId && downloading
                readonly property int deleteWidth: 116

                width: list.width
                height: downloading ? 58 : 46
                clip: true

                // Behind the row: the delete button the row slides away from.
                Rectangle {
                    visible: job.downloading
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    width: job.deleteWidth
                    radius: Ui.corner
                    color: deletePress.pressed ? Qt.darker(Ui.bad, 1.2) : Ui.bad
                    opacity: job.open ? 1 : 0
                    Behavior on opacity { NumberAnimation { duration: 150 } }
                    Row {
                        anchors.centerIn: parent
                        spacing: 6
                        Glyph { anchors.verticalCenter: parent.verticalCenter; name: "trash"; tint: Ui.onAccent; size: 18 }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: root.deletingId === job.jobId ? root.tr("deleting") : root.tr("delete")
                            color: Ui.onAccent
                            font.pixelSize: 14
                            font.weight: Font.DemiBold
                            font.family: Ui.font
                        }
                    }
                    MouseArea {
                        id: deletePress
                        anchors.fill: parent
                        // Armed a moment after the row opens: a quick double tap
                        // on the row must not delete anything.
                        enabled: job.open && root.armed && root.deletingId === ""
                        onClicked: root.deleteJob(job.jobId)
                    }
                }

                // The row itself; a tap on a download slides it over.
                Rectangle {
                    id: face
                    width: parent.width
                    height: parent.height
                    x: job.open ? -(job.deleteWidth + 8) : 0
                    Behavior on x { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
                    radius: Ui.corner
                    color: job.kind === "finished" ? "transparent" : (facePress.pressed && job.downloading ? Ui.pressed : Ui.surface)
                    border.width: job.kind === "finished" ? 0 : 1
                    border.color: job.open ? Qt.alpha(Ui.bad, 0.6) : Ui.border

                    MouseArea {
                        id: facePress
                        anchors.fill: parent
                        // A download opens or closes; any other row just closes the open one.
                        onClicked: job.downloading ? root.toggleRow(job.jobId) : root.openId = ""
                    }

                    // How far along: a fill behind the row, the way the lights show their level
                    Rectangle {
                        visible: job.downloading && job.percent > 0
                        anchors.left: parent.left
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        anchors.margins: 1
                        radius: Math.max(0, Ui.corner - 1)
                        width: Math.max(radius * 2, (parent.width - 2) * job.percent / 100)
                        color: Qt.alpha(job.toneColor, 0.12)
                    }
                    Rectangle {
                        visible: job.downloading
                        anchors.left: parent.left
                        anchors.bottom: parent.bottom
                        anchors.leftMargin: 1
                        anchors.bottomMargin: 1
                        height: 3
                        radius: 1.5
                        width: (parent.width - 2) * job.percent / 100
                        color: job.toneColor
                    }

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 12
                        anchors.rightMargin: 12
                        spacing: 12

                        Glyph {
                            name: job.kind === "finished" ? (job.status === "Failed" ? "circle-x" : "circle-check")
                                  : job.kind === "processing" ? "package" : "download"
                            tint: job.toneColor
                            size: 20
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            spacing: 1
                            Text {
                                Layout.fillWidth: true
                                text: job.name
                                color: job.kind === "finished" ? Ui.muted : Ui.fg
                                font.pixelSize: 15
                                font.weight: job.downloading ? Font.Medium : Font.Normal
                                font.family: Ui.font
                                elide: Text.ElideMiddle
                            }
                            Text {
                                Layout.fillWidth: true
                                visible: text !== ""
                                text: {
                                    if (job.downloading)
                                        return root.size(job.sizeMb - job.leftMb) + " / " + root.size(job.sizeMb)
                                    if (job.kind === "processing") return job.action
                                    if (job.status === "Failed") return job.error
                                    return root.size(job.sizeMb)
                                }
                                color: job.status === "Failed" ? Ui.bad : Ui.muted
                                font.pixelSize: 13
                                font.family: Ui.font
                                elide: Text.ElideRight
                            }
                        }
                        Text {
                            visible: job.downloading
                            text: Math.floor(job.percent) + "%"
                            color: Ui.fg
                            font.pixelSize: 15
                            font.family: root.theme ? root.theme["font-mono"] : "monospace"
                        }
                        Text {
                            // Time left while it moves, how long ago once finished.
                            visible: text !== ""
                            text: job.kind === "finished" ? (root.minute, root.ago(job.completed))
                                  : job.downloading && job.status === "Downloading" ? root.duration(job.eta)
                                  : root.statusText(job.status)
                            color: job.downloading && job.status === "Downloading" ? Ui.fg : job.toneColor
                            font.pixelSize: 14
                            font.family: Ui.font
                            horizontalAlignment: Text.AlignRight
                            Layout.minimumWidth: 64
                        }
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
