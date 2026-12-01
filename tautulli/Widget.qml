import QtQuick
import QtQuick.Layouts
import EdgeDash

/*
 * Tautulli: the top half is what Plex is playing now, one card per stream
 * with poster, who and on what, where it stands, how it is delivered (direct
 * play, direct stream or transcode), where the viewer is (LAN or WAN, with
 * the address) and the bandwidth. The bottom half is what was played last.
 * With nothing playing, the top shrinks to one line and the history gets the
 * room. Wide tiles lay both out in two columns. Compact: only what plays.
 *
 * Both lists are ListModels patched in place: progress moves every few
 * seconds without rebuilding the cards or reloading the posters.
 */
Item {
    id: root
    property var theme
    readonly property var moduleNames: ["tautulli"]
    property var options: ({})
    property bool compact: false

    property var payload: null
    property string sessionsKey: ""
    property string historyKey: ""

    readonly property bool ready: payload !== null && payload.available === true
    readonly property bool stale: ready && payload.stale === true
    readonly property bool playing: ready && sessions.count > 0
    readonly property int columns: width >= 1100 ? 2 : 1
    readonly property string message: {
        if (!payload) return tr("connecting")
        if (payload.reason === "not_configured") return tr("not_configured")
        if (payload.available !== true) {
            if (payload.reason === "auth") return tr("auth_failed")
            return tr("unreachable").replace("{reason}", payload.error || "")
        }
        return ""
    }

    function tr(key) { return bridge.tr("widget.tautulli." + key) }

    /** Opens a title's page in Tautulli, in the desktop's browser; only web addresses. */
    function openLink(link) {
        if (/^https?:\/\//.test(link)) Qt.openUrlExternally(link)
    }

    // -- formatting ----------------------------------------------------------

    function mbps(kbps) {
        if (!(kbps > 0)) return "0 kbps"
        return kbps >= 1000 ? (kbps / 1000).toFixed(1) + " Mbps" : kbps + " kbps"
    }
    function clock(s) {
        if (!(s >= 0)) return ""
        var h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), sec = s % 60
        var mm = (h > 0 && m < 10 ? "0" : "") + m
        return (h > 0 ? h + ":" : "") + mm + ":" + (sec < 10 ? "0" : "") + sec
    }
    function ago(ts) {
        if (!ts) return ""
        var s = Math.max(0, Math.floor(Date.now() / 1000 - ts))
        if (s < 60) return tr("just_now")
        if (s < 3600) return tr("ago").replace("{t}", Math.floor(s / 60) + "m")
        if (s < 86400) return tr("ago").replace("{t}", Math.floor(s / 3600) + "h")
        return tr("ago").replace("{t}", Math.floor(s / 86400) + "d")
    }
    function tone(decision) {
        if (decision === "transcode") return Ui.warn
        if (decision === "direct stream") return Ui.accent
        return Ui.ok
    }
    function decisionText(decision) {
        return tr(decision === "transcode" ? "transcode" : decision === "direct stream" ? "direct_stream" : "direct_play")
    }
    function kindGlyph(kind) {
        return kind === "episode" ? "device-tv" : kind === "track" ? "music" : "movie"
    }

    // -- data ----------------------------------------------------------------

    ListModel { id: sessions }
    ListModel { id: played }

    /** Rebuild a model when its set of ids changes, otherwise patch it. */
    function sync(model, list, key, keyName) {
        if (key !== root[keyName]) {
            model.clear()
            for (var i = 0; i < list.length; i++) model.append(list[i])
            root[keyName] = key
        } else {
            for (var j = 0; j < list.length; j++)
                for (var field in list[j]) model.setProperty(j, field, list[j][field])
        }
    }

    function receive(module, data) {
        payload = data
        var now = [], past = []
        if (data && data.available === true) {
            var s = data.sessions || []
            for (var i = 0; i < s.length; i++) now.push({
                "sessionId": String(s[i].id), "title": String(s[i].title), "subtitle": String(s[i].subtitle || ""),
                "kind": String(s[i].kind), "user": String(s[i].user), "player": String(s[i].player || ""),
                "product": String(s[i].product || ""), "state": String(s[i].state), "progress": Number(s[i].progress || 0),
                "position": Number(s[i].position || 0), "duration": Number(s[i].duration || 0),
                "decision": String(s[i].decision), "sourceRes": String(s[i].source_res || ""),
                "streamRes": String(s[i].stream_res || ""), "hw": s[i].hw === true,
                "location": String(s[i].location || ""), "ip": String(s[i].ip || ""), "relayed": s[i].relayed === true,
                "bandwidth": Number(s[i].bandwidth || 0), "poster": String(s[i].poster || ""),
                "link": String(s[i].link || "")
            })
            var h = compact ? [] : (data.history || [])
            for (var j = 0; j < h.length; j++) past.push({
                "playId": String(h[j].id), "title": String(h[j].title), "subtitle": String(h[j].subtitle || ""),
                "kind": String(h[j].kind), "user": String(h[j].user), "product": String(h[j].product || ""),
                "when": Number(h[j].when || 0), "percent": Number(h[j].percent || 0), "watched": h[j].watched === true,
                "decision": String(h[j].decision), "poster": String(h[j].poster || ""),
                "link": String(h[j].link || "")
            })
        }
        sync(sessions, now, now.map(function (r) { return r.sessionId }).join("|"), "sessionsKey")
        sync(played, past, past.map(function (r) { return r.playId }).join("|"), "historyKey")
    }

    property int minute: 0
    Timer { interval: 60000; repeat: true; running: root.visible; onTriggered: root.minute++ }

    // A poster, or the kind of thing it is until one is there.
    component Poster: Rectangle {
        property string source
        property string kind
        radius: 4
        color: Ui.track
        clip: true
        Glyph {
            anchors.centerIn: parent
            visible: art.status !== Image.Ready
            name: root.kindGlyph(parent.kind)
            tint: Ui.muted
            size: Math.min(24, parent.width * 0.5)
        }
        Image {
            id: art
            anchors.fill: parent
            source: parent.source
            sourceSize: Qt.size(parent.width * 2, parent.height * 2)
            fillMode: Image.PreserveAspectCrop
            asynchronous: true
        }
    }

    // A word in a tinted pill.
    component Pill: Rectangle {
        property string text
        property color tint: Ui.muted
        implicitWidth: label.implicitWidth + 18
        implicitHeight: 24
        radius: Ui.pill(height)
        color: Qt.alpha(tint, 0.16)
        Text {
            id: label
            anchors.centerIn: parent
            text: parent.text
            color: parent.tint
            font.pixelSize: 12
            font.weight: Font.DemiBold
            font.family: Ui.font
        }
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
            Text {
                visible: root.stale
                text: root.tr("offline")
                color: Ui.warn
                font.pixelSize: 14
                font.family: Ui.font
            }
            Pill {
                visible: root.playing
                text: (root.ready && root.payload.count === 1 ? root.tr("stream") : root.tr("streams"))
                      .replace("{n}", root.ready ? root.payload.count : 0)
                tint: Ui.accent
            }
            Pill {
                visible: root.ready && root.payload.transcodes > 0
                text: (root.ready && root.payload.transcodes === 1 ? root.tr("transcode_one") : root.tr("transcodes"))
                      .replace("{n}", root.ready ? root.payload.transcodes : 0)
                tint: Ui.warn
            }
            Text {
                visible: root.playing
                text: root.ready ? root.mbps(root.payload.bandwidth) : ""
                color: Ui.accent
                font.pixelSize: 20
                font.weight: Font.Medium
                font.family: root.theme ? root.theme["font-mono"] : "monospace"
            }
            Text {
                visible: root.playing && !root.compact
                text: root.ready ? root.tr("wan_lan").replace("{wan}", root.mbps(root.payload.wan_bandwidth))
                                                     .replace("{lan}", root.mbps(root.payload.lan_bandwidth)) : ""
                color: Ui.muted
                font.pixelSize: 13
                font.family: Ui.font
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

        // -- now playing ------------------------------------------------------

        Text {
            visible: root.ready && !root.playing
            text: root.tr("nothing_playing")
            color: Ui.muted
            font.pixelSize: 16
            font.family: Ui.font
            Layout.fillWidth: true
            Layout.bottomMargin: 10
            horizontalAlignment: root.compact ? Text.AlignHCenter : Text.AlignLeft
        }

        Flickable {
            id: nowView
            visible: root.playing
            Layout.fillWidth: true
            Layout.fillHeight: true
            // Half and half with the history; all of it in compact.
            Layout.preferredHeight: 100
            clip: true
            contentHeight: nowGrid.implicitHeight
            boundsBehavior: Flickable.StopAtBounds

            GridLayout {
                id: nowGrid
                width: nowView.width
                columns: root.columns
                columnSpacing: 8
                rowSpacing: 8

                Repeater {
                    model: sessions

                    Rectangle {
                        id: card
                        required property string title
                        required property string subtitle
                        required property string kind
                        required property string user
                        required property string player
                        required property string product
                        required property string state
                        required property real progress
                        required property real position
                        required property real duration
                        required property string decision
                        required property string sourceRes
                        required property string streamRes
                        required property bool hw
                        required property string location
                        required property string ip
                        required property bool relayed
                        required property real bandwidth
                        required property string poster
                        required property string link

                        Layout.fillWidth: true
                        Layout.preferredHeight: 112
                        radius: Ui.corner
                        color: cardPress.pressed ? Ui.pressed : Ui.surface
                        border.width: 1
                        border.color: Ui.border

                        // A tap opens the title in Tautulli, in the browser.
                        MouseArea {
                            id: cardPress
                            anchors.fill: parent
                            enabled: card.link !== ""
                            onClicked: root.openLink(card.link)
                        }

                        // How far along, along the bottom edge
                        Rectangle {
                            anchors.left: parent.left
                            anchors.bottom: parent.bottom
                            anchors.leftMargin: 1
                            anchors.bottomMargin: 1
                            height: 3
                            radius: 1.5
                            width: (parent.width - 2) * card.progress / 100
                            color: card.state === "paused" ? Ui.muted : Ui.accent
                        }

                        RowLayout {
                            anchors.fill: parent
                            anchors.margins: 8
                            anchors.rightMargin: 12
                            spacing: 12

                            Poster {
                                implicitWidth: 64
                                implicitHeight: 96
                                source: card.poster
                                kind: card.kind
                            }

                            ColumnLayout {
                                Layout.fillWidth: true
                                Layout.minimumWidth: 0
                                spacing: 2
                                Text {
                                    Layout.fillWidth: true
                                    text: card.title
                                    color: Ui.fg
                                    font.pixelSize: 17
                                    font.weight: Font.DemiBold
                                    font.family: Ui.font
                                    elide: Text.ElideRight
                                }
                                Text {
                                    Layout.fillWidth: true
                                    visible: card.subtitle !== ""
                                    text: card.subtitle
                                    color: Ui.muted
                                    font.pixelSize: 14
                                    font.family: Ui.font
                                    elide: Text.ElideRight
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: [card.user, card.player || card.product].filter(function (p) { return p }).join("  ·  ")
                                    color: Ui.fg
                                    font.pixelSize: 13
                                    font.family: Ui.font
                                    elide: Text.ElideRight
                                }
                                Item { Layout.fillHeight: true }
                                Row {
                                    spacing: 6
                                    Glyph {
                                        anchors.verticalCenter: parent.verticalCenter
                                        name: card.state === "paused" ? "player-pause"
                                              : card.state === "buffering" ? "loader" : "player-play"
                                        tint: card.state === "paused" ? Ui.muted : Ui.accent
                                        size: 16
                                    }
                                    Text {
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: root.clock(card.position) + " / " + root.clock(card.duration)
                                        color: Ui.muted
                                        font.pixelSize: 13
                                        font.family: root.theme ? root.theme["font-mono"] : "monospace"
                                    }
                                }
                            }

                            // How it gets there, from where, and how much
                            ColumnLayout {
                                Layout.alignment: Qt.AlignTop | Qt.AlignRight
                                spacing: 5
                                Pill {
                                    Layout.alignment: Qt.AlignRight
                                    text: root.decisionText(card.decision) + (card.decision === "transcode" && card.hw ? "  HW" : "")
                                    tint: root.tone(card.decision)
                                }
                                Text {
                                    Layout.alignment: Qt.AlignRight
                                    visible: text !== ""
                                    text: card.decision === "transcode" && card.sourceRes && card.streamRes
                                          && card.sourceRes !== card.streamRes
                                          ? card.sourceRes + " → " + card.streamRes : card.streamRes || card.sourceRes
                                    color: Ui.muted
                                    font.pixelSize: 12
                                    font.family: Ui.font
                                }
                                Text {
                                    Layout.alignment: Qt.AlignRight
                                    text: (card.relayed ? root.tr("relay") : card.location.toUpperCase())
                                          + (card.ip ? "  " + card.ip : "")
                                    color: card.location === "wan" ? Ui.accent2 : Ui.muted
                                    font.pixelSize: 12
                                    font.family: root.theme ? root.theme["font-mono"] : "monospace"
                                }
                                Text {
                                    Layout.alignment: Qt.AlignRight
                                    text: root.mbps(card.bandwidth)
                                    color: Ui.fg
                                    font.pixelSize: 14
                                    font.family: root.theme ? root.theme["font-mono"] : "monospace"
                                }
                            }
                        }
                    }
                }
            }
        }

        // -- recently played ----------------------------------------------------

        SectionHeader {
            visible: root.ready && !root.compact
            text: root.tr("recent")
            Layout.topMargin: root.playing ? 12 : 0
            Layout.bottomMargin: 8
        }

        Text {
            visible: root.ready && !root.compact && played.count === 0
            text: root.tr("nothing_played")
            color: Ui.muted
            font.pixelSize: 15
            font.family: Ui.font
            Layout.fillWidth: true
        }

        Flickable {
            id: pastView
            visible: root.ready && !root.compact && played.count > 0
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.preferredHeight: 100
            clip: true
            contentHeight: pastGrid.implicitHeight
            boundsBehavior: Flickable.StopAtBounds

            GridLayout {
                id: pastGrid
                width: pastView.width
                columns: root.columns
                columnSpacing: 8
                rowSpacing: 6

                Repeater {
                    model: played

                    Rectangle {
                        id: entry
                        required property string title
                        required property string subtitle
                        required property string kind
                        required property string user
                        required property string product
                        required property real when
                        required property real percent
                        required property bool watched
                        required property string decision
                        required property string poster
                        required property string link

                        Layout.fillWidth: true
                        Layout.preferredHeight: 58
                        radius: Ui.corner
                        color: entryPress.pressed ? Ui.pressed : "transparent"
                        border.width: 1
                        border.color: Ui.border

                        MouseArea {
                            id: entryPress
                            anchors.fill: parent
                            enabled: entry.link !== ""
                            onClicked: root.openLink(entry.link)
                        }

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 6
                            anchors.rightMargin: 12
                            spacing: 10

                            Poster {
                                implicitWidth: 32
                                implicitHeight: 48
                                source: entry.poster
                                kind: entry.kind
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                Layout.minimumWidth: 0
                                spacing: 1
                                Text {
                                    Layout.fillWidth: true
                                    text: entry.subtitle ? entry.title + "   " + entry.subtitle : entry.title
                                    color: Ui.fg
                                    font.pixelSize: 15
                                    font.family: Ui.font
                                    elide: Text.ElideRight
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: [entry.user, entry.product, (root.minute, root.ago(entry.when))]
                                          .filter(function (p) { return p }).join("  ·  ")
                                    color: Ui.muted
                                    font.pixelSize: 13
                                    font.family: Ui.font
                                    elide: Text.ElideRight
                                }
                            }
                            Text {
                                text: root.decisionText(entry.decision)
                                color: root.tone(entry.decision)
                                font.pixelSize: 12
                                font.family: Ui.font
                            }
                            Glyph {
                                visible: entry.watched
                                name: "circle-check"
                                tint: Ui.ok
                                size: 18
                            }
                            Text {
                                visible: !entry.watched
                                text: entry.percent + "%"
                                color: Ui.muted
                                font.pixelSize: 13
                                font.family: root.theme ? root.theme["font-mono"] : "monospace"
                                horizontalAlignment: Text.AlignRight
                                Layout.minimumWidth: 36
                            }
                        }
                    }
                }
            }
        }

        // Compact with nothing playing: keep the line at the top.
        Item { visible: root.ready && root.compact && !root.playing; Layout.fillHeight: true }
    }
}
