import QtQuick
import QtQuick.Layouts
import EdgeDash

/*
 * Cider: the player on the left (artwork, the song, a bar to seek on, the
 * transport, love and dislike, add to library, volume) and, on a wide tile,
 * tabs on the right: Up Next (tap to jump), Playlists and Recently played
 * (tap to play) and the lyrics, which follow the song when they are timed
 * (tap a line to jump there). Compact, or a tile too narrow for both: the
 * player alone.
 *
 * A tap on the artwork opens the song's album over the tabs (over the whole
 * tile when there are none): its tracks, the one playing marked; a tap plays
 * the album from that track, the x goes back. With Cider closed, the message
 * has a button that opens it.
 *
 * The position runs on the tile's own clock from the position and moment
 * each frame carries; the module corrects it when it drifts.
 */
Item {
    id: root
    property var theme
    readonly property var moduleNames: ["cider"]
    property var options: ({})
    property bool compact: false

    property var payload: null
    readonly property bool ready: payload !== null && payload.available === true
    readonly property var song: ready ? payload.song : null
    readonly property bool wide: !compact && width >= 760
    property string tab: "queue"

    // The clock: where the song was, when, and whether it moves.
    property real basePos: 0
    property real baseAt: 0
    property bool playing: false
    property real duration: 0
    property real now: Date.now()
    readonly property real position: playing ? Math.min(duration || 1e9, basePos + Math.max(0, now - baseAt) / 1000)
                                             : basePos
    Timer {
        interval: 250
        repeat: true
        running: root.visible && root.playing
        onTriggered: root.now = Date.now()
    }

    property string failure: ""
    /** The quick-play pop-out. */
    property bool quickOpen: false

    /** The album view: open, the album once it arrived, or why it did not. */
    property bool albumOpen: false
    property var album: null
    property string albumError: ""

    /**
     * What quick play offers: the listener's own station, then each playlist
     * the tile's options name (Favorite Songs unless told otherwise), shuffled.
     */
    readonly property var quickItems: {
        var out = []
        if (!ready) return out
        var opts = options || {}
        if (opts.quick_station !== false && payload.station)
            out.push({ type: payload.station.type, id: payload.station.id, label: payload.station.name,
                       artwork: payload.station.artwork, mosaic: [], shuffle: false, glyph: "radio" })
        var names = opts.quick_playlists
        if (names === undefined || names === null) names = ["Favorite Songs"]
        if (typeof names === "string") names = names.split(",")
        var lists = payload.playlists || []
        for (var i = 0; i < names.length; i++) {
            var want = String(names[i]).trim().toLowerCase()
            if (want === "") continue
            for (var j = 0; j < lists.length; j++) {
                if (lists[j].name.toLowerCase() !== want) continue
                out.push({ type: lists[j].type, id: lists[j].id,
                           label: tr("quick.shuffle").replace("{name}", lists[j].name),
                           artwork: lists[j].artwork, mosaic: lists[j].mosaic || [], shuffle: true,
                           glyph: "arrows-shuffle" })
                break
            }
        }
        return out
    }

    function quickPlay(item) {
        send("play", { type: item.type, id: item.id, shuffle: item.shuffle })
        quickOpen = false
    }

    readonly property string message: {
        if (!payload) return tr("connecting")
        if (payload.reason === "not_configured") return tr("not_configured")
        if (payload.available !== true) {
            if (payload.reason === "auth") return tr("auth_failed")
            if (payload.closed === true) return tr("closed")
            return tr("unreachable").replace("{reason}", payload.error || "")
        }
        return ""
    }

    function tr(key) { return bridge.tr("widget.cider." + key) }
    function clock(s) {
        s = Math.max(0, Math.floor(s || 0))
        var m = Math.floor(s / 60), sec = s % 60
        return m + ":" + (sec < 10 ? "0" : "") + sec
    }

    // -- data ----------------------------------------------------------------

    ListModel { id: upNext }
    property string queueKey: ""
    property var playlists: []
    property var recent: []
    property string listsKey: ""
    property var lyricLines: []
    property bool lyricsSynced: false
    property string lyricsKey: ""

    function receive(module, data) {
        payload = data
        if (!data || data.available !== true) return
        basePos = data.position || 0
        baseAt = (data.position_at || Date.now() / 1000) * 1000
        playing = data.playing === true
        duration = data.duration || 0
        now = Date.now()

        var q = data.queue || []
        var key = q.map(function (i) { return i.index + ":" + i.name }).join("|")
        if (key !== queueKey) {
            upNext.clear()
            for (var i = 0; i < q.length; i++)
                upNext.append({ "queueIndex": q[i].index, "name": q[i].name, "artist": q[i].artist, "art": q[i].artwork })
            queueKey = key
        }
        var lk = JSON.stringify([data.playlists, data.recent])
        if (lk !== listsKey) {
            playlists = data.playlists || []
            recent = data.recent || []
            listsKey = lk
        }
        var ly = data.lyrics
        var lyk = ly ? ly.song + ":" + (ly.lines || []).length : ""
        if (lyk !== lyricsKey) {
            lyricLines = ly ? ly.lines || [] : []
            lyricsSynced = ly ? ly.synced === true : false
            lyricsKey = lyk
        }
        if (tab === "lyrics" && lyricLines.length === 0) tab = "queue"
    }

    function send(action, args) {
        failure = ""
        var xhr = new XMLHttpRequest()
        xhr.open("POST", bridge.api + "/api/modules/cider/command/" + action)
        xhr.setRequestHeader("Content-Type", "application/json")
        xhr.onreadystatechange = function () {
            if (xhr.readyState !== XMLHttpRequest.DONE) return
            var answer = {}
            try { answer = JSON.parse(xhr.responseText) } catch (e) { answer = {} }
            if (answer.ok !== true) {
                failure = answer.error || answer.detail || ("HTTP " + xhr.status)
                clearFailure.restart()
            }
        }
        xhr.send(JSON.stringify(args || {}))
    }
    Timer { id: clearFailure; interval: 4000; onTriggered: root.failure = "" }

    /** A command whose answer the tile needs: `done(answer)` gets it. */
    function request(action, args, done) {
        var xhr = new XMLHttpRequest()
        xhr.open("POST", bridge.api + "/api/modules/cider/command/" + action)
        xhr.setRequestHeader("Content-Type", "application/json")
        xhr.onreadystatechange = function () {
            if (xhr.readyState !== XMLHttpRequest.DONE) return
            var answer = {}
            try { answer = JSON.parse(xhr.responseText) } catch (e) { answer = {} }
            if (answer.ok !== true && !answer.error) answer.error = answer.detail || ("HTTP " + xhr.status)
            done(answer)
        }
        xhr.send(JSON.stringify(args || {}))
    }

    function openAlbum() {
        if (!song) return
        albumOpen = true
        quickOpen = false
        // The same album again shows at once; another waits for its tracks.
        if (!album || album.name !== song.album) album = null
        albumError = ""
        request("album", {}, function (answer) {
            if (answer.ok === true) album = answer.album
            else albumError = answer.error
        })
    }

    function togglePlay() {
        // At once on the tile; the module's next frame confirms it.
        basePos = position
        baseAt = Date.now()
        now = baseAt
        playing = !playing
        send("toggle")
    }
    function seek(seconds) {
        basePos = seconds
        baseAt = Date.now()
        now = baseAt
        send("seek", { position: seconds })
    }

    /** The lyric line playing now, -1 before the first. */
    readonly property int lyricIndex: {
        if (!lyricsSynced) return -1
        var at = -1
        for (var i = 0; i < lyricLines.length; i++) {
            if (lyricLines[i].start <= position + 0.15) at = i
            else break
        }
        return at
    }

    // -- building blocks ---------------------------------------------------

    // A square of artwork, or a note until it loads. `mosaic`: covers to tile
    // two by two when there is no artwork of its own.
    component Art: Rectangle {
        id: artBox
        property string source
        property var mosaic: []
        radius: Math.min(8, Ui.corner)
        color: Ui.track
        clip: true
        Glyph {
            anchors.centerIn: parent
            visible: picture.status !== Image.Ready
            name: "music"
            tint: Ui.muted
            size: Math.min(28, parent.width * 0.4)
        }
        Image {
            id: picture
            anchors.fill: parent
            source: parent.source
            sourceSize: Qt.size(parent.width * 2, parent.height * 2)
            fillMode: Image.PreserveAspectCrop
            asynchronous: true
        }
        Grid {
            readonly property var covers: artBox.mosaic || []
            visible: artBox.source === "" && covers.length > 0
            anchors.fill: parent
            columns: covers.length >= 4 ? 2 : 1
            Repeater {
                model: parent.covers.length >= 4 ? parent.covers.slice(0, 4) : parent.covers.slice(0, 1)
                Image {
                    required property var modelData
                    width: artBox.width / (artBox.mosaic.length >= 4 ? 2 : 1)
                    height: width
                    source: modelData
                    sourceSize: Qt.size(width * 2, height * 2)
                    fillMode: Image.PreserveAspectCrop
                    asynchronous: true
                }
            }
        }
    }

    // -- view ------------------------------------------------------------------

    Column {
        anchors.centerIn: parent
        width: parent.width
        visible: root.message !== ""
        spacing: 16
        Text {
            width: parent.width
            text: root.message
            color: Ui.muted
            font.pixelSize: 18
            font.family: Ui.font
            wrapMode: Text.WordWrap
            horizontalAlignment: Text.AlignHCenter
        }
        // Closed here: open it. The module waits for it and the tile follows.
        ActionButton {
            readonly property bool launching: root.payload !== null && root.payload.launching === true
            anchors.horizontalCenter: parent.horizontalCenter
            visible: root.payload !== null && root.payload.closed === true && root.payload.can_launch === true
            enabled: !launching
            opacity: launching ? 0.6 : 1
            icon: "player-play"
            label: launching ? root.tr("launching") : root.tr("launch")
            filled: true
            onTapped: root.send("launch")
        }
        Text {
            width: parent.width
            visible: root.failure !== "" && !root.ready
            text: root.failure
            color: Ui.bad
            font.pixelSize: 14
            font.family: Ui.font
            wrapMode: Text.WordWrap
            horizontalAlignment: Text.AlignHCenter
        }
    }

    RowLayout {
        anchors.fill: parent
        visible: root.ready
        spacing: 18

        // -- the player ---------------------------------------------------------
        ColumnLayout {
            id: player
            Layout.fillHeight: true
            Layout.fillWidth: !root.wide
            Layout.preferredWidth: root.wide ? Math.min(460, Math.max(340, root.width * 0.4)) : -1
            Layout.maximumWidth: root.wide ? 460 : 100000
            spacing: 10

            GridLayout {
                id: top
                // Tall: the artwork on top, as big as the room allows, the song
                // centred under it. Short: the artwork beside the song.
                readonly property bool tall: player.height - 200 - 110 > player.width * 0.55
                readonly property real side: tall
                    ? Math.max(64, Math.min(360, root.wide ? player.width : player.width - 100, player.height - 200 - 110))
                    : Math.max(64, Math.min(280, player.width * 0.52, player.height - 200))
                columns: tall ? 1 : 2
                columnSpacing: 14
                rowSpacing: 12
                Layout.fillWidth: true

                Art {
                    Layout.preferredWidth: top.side
                    Layout.preferredHeight: top.side
                    Layout.alignment: top.tall ? Qt.AlignHCenter : Qt.AlignTop
                    source: root.song ? root.song.artwork : ""
                    // The album this song is on.
                    TapHandler { enabled: root.song !== null; onTapped: root.openAlbum() }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.preferredHeight: top.tall ? -1 : top.side
                    Layout.minimumWidth: 0
                    // Without tabs beside it, the player reaches the corner
                    // where the quick-play button sits.
                    Layout.rightMargin: !root.wide && !top.tall ? Ui.touch : 0
                    spacing: 3
                    Text {
                        Layout.fillWidth: true
                        text: root.song ? root.song.name : root.tr("nothing_playing")
                        color: Ui.fg
                        font.pixelSize: top.tall ? 23 : 21
                        font.weight: Font.DemiBold
                        font.family: Ui.font
                        wrapMode: Text.WordWrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                        horizontalAlignment: top.tall ? Text.AlignHCenter : Text.AlignLeft
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: root.song !== null
                        text: root.song ? (top.tall && root.song.album
                                           ? root.song.artist + "  ·  " + root.song.album : root.song.artist) : ""
                        color: Ui.accent
                        font.pixelSize: 16
                        font.family: Ui.font
                        elide: Text.ElideRight
                        horizontalAlignment: top.tall ? Text.AlignHCenter : Text.AlignLeft
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: !top.tall && root.song !== null && root.song.album !== ""
                        text: root.song ? root.song.album : ""
                        color: Ui.muted
                        font.pixelSize: 14
                        font.family: Ui.font
                        elide: Text.ElideRight
                    }
                    Row {
                        visible: root.song !== null
                        Layout.topMargin: 4
                        Layout.alignment: top.tall ? Qt.AlignHCenter : Qt.AlignLeft
                        spacing: 2
                        IconButton {
                            icon: "heart"
                            tint: root.ready && root.payload.rating === 1 ? Ui.bad : Ui.muted
                            on: root.ready && root.payload.rating === 1
                            onTapped: root.send("love")
                        }
                        IconButton {
                            icon: "thumb-down"
                            tint: root.ready && root.payload.rating === -1 ? Ui.warn : Ui.muted
                            on: root.ready && root.payload.rating === -1
                            onTapped: root.send("dislike")
                        }
                        IconButton {
                            icon: root.ready && root.payload.in_library ? "check" : "library-plus"
                            tint: root.ready && root.payload.in_library ? Ui.ok : Ui.muted
                            enabled: root.ready && !root.payload.in_library
                            onTapped: root.send("add")
                        }
                    }
                    Item { visible: !top.tall; Layout.fillHeight: true }
                }
            }

            // The controls stay together at the bottom.
            Item { Layout.fillHeight: true }

            // Where in the song: drag to seek, sent when the finger lifts.
            RowLayout {
                Layout.fillWidth: true
                spacing: 10
                Text {
                    text: root.clock(seekBar.held ? seekBar.shown : root.position)
                    color: Ui.muted
                    font.pixelSize: 13
                    font.family: root.theme ? root.theme["font-mono"] : "monospace"
                    Layout.minimumWidth: 40
                }
                Slider {
                    id: seekBar
                    Layout.fillWidth: true
                    implicitHeight: 36
                    maximum: Math.max(1, Math.round(root.duration))
                    value: Math.round(root.position)
                    dimmed: !root.song
                    onFinished: function (value) { root.seek(value) }
                }
                Text {
                    text: root.clock(root.duration)
                    color: Ui.muted
                    font.pixelSize: 13
                    font.family: root.theme ? root.theme["font-mono"] : "monospace"
                    Layout.minimumWidth: 40
                    horizontalAlignment: Text.AlignRight
                }
            }

            // The transport
            RowLayout {
                Layout.alignment: Qt.AlignHCenter
                spacing: 12
                IconButton {
                    icon: "arrows-shuffle"
                    tint: root.ready && root.payload.shuffle ? Ui.accent : Ui.muted
                    on: root.ready && root.payload.shuffle
                    onTapped: root.send("shuffle")
                }
                IconButton { icon: "player-skip-back"; iconSize: 26; onTapped: root.send("previous") }
                Rectangle {
                    implicitWidth: 64
                    implicitHeight: 64
                    radius: Ui.pill(height)
                    color: playPress.pressed ? Qt.darker(Ui.accent, 1.2) : Ui.accent
                    Glyph {
                        anchors.centerIn: parent
                        anchors.horizontalCenterOffset: root.playing ? 0 : 2
                        name: root.playing ? "player-pause" : "player-play"
                        tint: Ui.onAccent
                        size: 30
                    }
                    MouseArea { id: playPress; anchors.fill: parent; onClicked: root.togglePlay() }
                }
                IconButton { icon: "player-skip-forward"; iconSize: 26; onTapped: root.send("next") }
                IconButton {
                    icon: root.ready && root.payload.repeat === "one" ? "repeat-once" : "repeat"
                    tint: root.ready && root.payload.repeat !== "none" ? Ui.accent : Ui.muted
                    on: root.ready && root.payload.repeat !== "none"
                    onTapped: root.send("repeat")
                }
            }

            // Cider's volume, sent as the finger moves.
            RowLayout {
                Layout.fillWidth: true
                spacing: 10
                Glyph {
                    name: volumeBar.shown === 0 ? "volume-3" : volumeBar.shown < 50 ? "volume-2" : "volume"
                    tint: Ui.muted
                    size: 20
                }
                Slider {
                    id: volumeBar
                    Layout.fillWidth: true
                    implicitHeight: 32
                    maximum: 100
                    value: root.ready ? Math.round(root.payload.volume * 100) : 0
                    onMoved: function (value) { root.send("volume", { volume: value / 100 }) }
                    onFinished: function (value) { root.send("volume", { volume: value / 100 }) }
                }
            }

            Text {
                visible: root.failure !== ""
                text: root.failure
                color: Ui.bad
                font.pixelSize: 13
                font.family: Ui.font
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
        }

        // -- the tabs ---------------------------------------------------------------
        ColumnLayout {
            id: tabsColumn
            visible: root.wide
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            spacing: 10

            Row {
                spacing: 8
                Repeater {
                    model: [
                        { key: "queue", label: root.tr("tab.queue") },
                        { key: "playlists", label: root.tr("tab.playlists") },
                        { key: "recent", label: root.tr("tab.recent") },
                        { key: "lyrics", label: root.tr("tab.lyrics") }
                    ]
                    Chip {
                        required property var modelData
                        visible: modelData.key !== "lyrics" || root.lyricLines.length > 0
                        label: modelData.label
                        on: root.tab === modelData.key
                        onTapped: root.tab = modelData.key
                    }
                }
            }

            // Up Next: tap a song to jump to it.
            ListView {
                id: queueList
                visible: root.tab === "queue"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                spacing: 4
                boundsBehavior: Flickable.StopAtBounds
                model: upNext
                delegate: Rectangle {
                    id: queued
                    required property int queueIndex
                    required property string name
                    required property string artist
                    required property string art
                    width: queueList.width
                    height: 52
                    radius: Ui.corner
                    color: queuedPress.pressed ? Ui.pressed : "transparent"
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 4
                        anchors.rightMargin: 8
                        spacing: 12
                        Art { Layout.preferredWidth: 44; Layout.preferredHeight: 44; source: queued.art }
                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            spacing: 1
                            Text {
                                Layout.fillWidth: true
                                text: queued.name
                                color: Ui.fg
                                font.pixelSize: 15
                                font.family: Ui.font
                                elide: Text.ElideRight
                            }
                            Text {
                                Layout.fillWidth: true
                                text: queued.artist
                                color: Ui.muted
                                font.pixelSize: 13
                                font.family: Ui.font
                                elide: Text.ElideRight
                            }
                        }
                    }
                    MouseArea { id: queuedPress; anchors.fill: parent; onClicked: root.send("jump", { index: queued.queueIndex }) }
                }
                Text {
                    anchors.centerIn: parent
                    visible: upNext.count === 0
                    text: root.tr("queue_empty")
                    color: Ui.muted
                    font.pixelSize: 15
                    font.family: Ui.font
                }
            }

            // Playlists and Recently played: tap to play.
            GridView {
                id: shelf
                visible: root.tab === "playlists" || root.tab === "recent"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                readonly property int across: Math.max(2, Math.floor(width / 150))
                cellWidth: Math.floor(width / across)
                cellHeight: cellWidth + 40
                model: root.tab === "playlists" ? root.playlists : root.recent
                delegate: Item {
                    id: shelved
                    required property var modelData
                    width: shelf.cellWidth
                    height: shelf.cellHeight
                    Column {
                        anchors.fill: parent
                        anchors.margins: 6
                        spacing: 4
                        Art {
                            width: parent.width
                            height: parent.width
                            source: shelved.modelData.artwork
                            mosaic: shelved.modelData.mosaic || []
                            opacity: shelfPress.pressed ? 0.7 : 1
                        }
                        Text {
                            width: parent.width
                            text: shelved.modelData.name
                            color: Ui.fg
                            font.pixelSize: 13
                            font.family: Ui.font
                            elide: Text.ElideRight
                        }
                        Text {
                            width: parent.width
                            visible: text !== ""
                            text: shelved.modelData.artist || ""
                            color: Ui.muted
                            font.pixelSize: 12
                            font.family: Ui.font
                            elide: Text.ElideRight
                        }
                    }
                    MouseArea {
                        id: shelfPress
                        anchors.fill: parent
                        onClicked: root.send("play", { type: shelved.modelData.type, id: shelved.modelData.id })
                    }
                }
                Text {
                    anchors.centerIn: parent
                    visible: shelf.count === 0
                    text: root.tr("shelf_empty")
                    color: Ui.muted
                    font.pixelSize: 15
                    font.family: Ui.font
                }
            }

            // The lyrics: the line playing now in the middle, tap a line to go there.
            ListView {
                id: lyricList
                visible: root.tab === "lyrics"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                spacing: 6
                boundsBehavior: Flickable.StopAtBounds
                model: root.lyricLines
                currentIndex: root.lyricIndex
                highlightFollowsCurrentItem: false
                onCurrentIndexChanged: if (currentIndex >= 0 && visible) positionViewAtIndex(currentIndex, ListView.Center)
                onVisibleChanged: if (visible && currentIndex >= 0) positionViewAtIndex(currentIndex, ListView.Center)
                delegate: Text {
                    id: line
                    required property var modelData
                    required property int index
                    readonly property bool current: index === root.lyricIndex
                    width: lyricList.width
                    text: modelData.text
                    color: current ? Ui.accent : (root.lyricsSynced && index < root.lyricIndex ? Ui.muted : Ui.fg)
                    opacity: !root.lyricsSynced || current || index > root.lyricIndex ? 1 : 0.6
                    font.pixelSize: current ? 22 : 18
                    font.weight: current ? Font.DemiBold : Font.Normal
                    font.family: Ui.font
                    wrapMode: Text.WordWrap
                    MouseArea {
                        anchors.fill: parent
                        enabled: root.lyricsSynced
                        onClicked: root.seek(line.modelData.start)
                    }
                }
            }
        }
    }

    // -- the album ---------------------------------------------------------------

    // Over the tabs on a wide tile, so the player stays; over everything otherwise.
    Rectangle {
        id: albumView
        x: root.wide ? tabsColumn.x : 0
        width: root.wide ? tabsColumn.width : root.width
        height: root.height
        visible: root.albumOpen && root.ready
        z: 8
        color: Ui.bg
        // Taps on the empty part stay here instead of reaching the tabs below.
        MouseArea { anchors.fill: parent }

        ColumnLayout {
            anchors.fill: parent
            spacing: 10
            RowLayout {
                Layout.fillWidth: true
                spacing: 12
                Art {
                    Layout.preferredWidth: 64
                    Layout.preferredHeight: 64
                    source: root.album ? root.album.artwork : ""
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    spacing: 2
                    Text {
                        Layout.fillWidth: true
                        text: root.album ? root.album.name : (root.song ? root.song.album : "")
                        color: Ui.fg
                        font.pixelSize: 19
                        font.weight: Font.DemiBold
                        font.family: Ui.font
                        elide: Text.ElideRight
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: root.album !== null
                        text: root.album ? root.album.artist + (root.album.year ? "  ·  " + root.album.year : "") : ""
                        color: Ui.accent
                        font.pixelSize: 15
                        font.family: Ui.font
                        elide: Text.ElideRight
                    }
                }
                IconButton { icon: "x"; onTapped: root.albumOpen = false }
            }

            Text {
                visible: root.album === null
                Layout.fillWidth: true
                Layout.fillHeight: true
                text: root.albumError !== "" ? root.albumError : root.tr("album.loading")
                color: root.albumError !== "" ? Ui.bad : Ui.muted
                font.pixelSize: 15
                font.family: Ui.font
                wrapMode: Text.WordWrap
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
            }

            // The tracks: tap one to play the album from there.
            ListView {
                id: albumTracks
                visible: root.album !== null
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                model: root.album ? root.album.tracks : []
                delegate: Rectangle {
                    id: trackRow
                    required property var modelData
                    required property int index
                    readonly property bool current: root.song !== null
                        && (modelData.id === root.song.catalog_id || modelData.id === root.song.id)
                    width: albumTracks.width
                    height: Math.max(Ui.touch, 46)
                    radius: Math.min(8, Ui.corner)
                    color: press.pressed ? Ui.pressed : current ? Qt.alpha(Ui.accent, 0.12) : "transparent"
                    opacity: modelData.playable ? 1 : 0.4
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 10
                        anchors.rightMargin: 10
                        spacing: 12
                        Text {
                            Layout.preferredWidth: root.album && root.album.discs > 1 ? 40 : 26
                            text: (root.album && root.album.discs > 1 ? trackRow.modelData.disc + "." : "")
                                  + trackRow.modelData.number
                            color: trackRow.current ? Ui.accent : Ui.muted
                            font.pixelSize: 14
                            font.family: root.theme ? root.theme["font-mono"] : "monospace"
                            horizontalAlignment: Text.AlignRight
                        }
                        Text {
                            Layout.fillWidth: true
                            text: trackRow.modelData.name
                            color: trackRow.current ? Ui.accent : Ui.fg
                            font.pixelSize: 16
                            font.weight: trackRow.current ? Font.DemiBold : Font.Normal
                            font.family: Ui.font
                            elide: Text.ElideRight
                        }
                        Text {
                            text: root.clock(trackRow.modelData.duration)
                            color: Ui.muted
                            font.pixelSize: 14
                            font.family: root.theme ? root.theme["font-mono"] : "monospace"
                        }
                    }
                    MouseArea {
                        id: press
                        anchors.fill: parent
                        enabled: trackRow.modelData.playable && !trackRow.current
                        onClicked: root.send("play_album", { album: root.album.id, track: trackRow.modelData.id })
                    }
                }
            }
        }
    }

    // -- quick play ------------------------------------------------------------

    // In the corner: launching something is not about the song now playing.
    IconButton {
        anchors.top: parent.top
        anchors.right: parent.right
        visible: root.ready && !root.albumOpen
        z: 5
        icon: "bolt"
        tint: Ui.accent
        on: root.quickOpen
        onTapped: root.quickOpen = !root.quickOpen
    }

    Rectangle {
        anchors.fill: parent
        visible: root.quickOpen && root.ready
        z: 10
        // Square: the tile around it is already rounded, and round corners
        // here would let the artwork below show through.
        color: Ui.bg
        // Taps beside the cards stay here instead of reaching the player below.
        MouseArea { anchors.fill: parent }

        ColumnLayout {
            anchors.fill: parent
            spacing: 10
            RowLayout {
                Layout.fillWidth: true
                Glyph { name: "bolt"; tint: Ui.accent; size: 20 }
                Text {
                    Layout.fillWidth: true
                    text: root.tr("quick.title")
                    color: Ui.fg
                    font.pixelSize: 18
                    font.weight: Font.DemiBold
                    font.family: Ui.font
                }
                IconButton { icon: "x"; onTapped: root.quickOpen = false }
            }
            Text {
                visible: root.quickItems.length === 0
                Layout.fillWidth: true
                Layout.fillHeight: true
                text: root.tr("quick.none")
                color: Ui.muted
                font.pixelSize: 15
                font.family: Ui.font
                wrapMode: Text.WordWrap
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
            }
            Flickable {
                id: quickView
                visible: root.quickItems.length > 0
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                contentWidth: quickRow.width
                flickableDirection: Flickable.HorizontalFlick
                boundsBehavior: Flickable.StopAtBounds
                // As big as the height allows, at least two side by side when it fits.
                readonly property real card: Math.max(90, Math.min(height - 60, (width - 12) / Math.max(2, Math.min(3, root.quickItems.length)) - 12))
                Row {
                    id: quickRow
                    height: parent.height
                    spacing: 16
                    Repeater {
                        model: root.quickItems
                        Item {
                            id: quick
                            required property var modelData
                            width: quickView.card
                            height: quickView.height
                            Column {
                                anchors.horizontalCenter: parent.horizontalCenter
                                spacing: 8
                                Art {
                                    width: quickView.card
                                    height: quickView.card
                                    source: quick.modelData.artwork
                                    mosaic: quick.modelData.mosaic
                                    opacity: quickPress.pressed ? 0.7 : 1
                                    Rectangle {
                                        anchors.right: parent.right
                                        anchors.bottom: parent.bottom
                                        anchors.margins: 8
                                        width: 40
                                        height: 40
                                        radius: 20
                                        color: Ui.accent
                                        Glyph { anchors.centerIn: parent; name: quick.modelData.glyph; tint: Ui.onAccent; size: 22 }
                                    }
                                }
                                Text {
                                    width: quickView.card
                                    text: quick.modelData.label
                                    color: Ui.fg
                                    font.pixelSize: 15
                                    font.weight: Font.Medium
                                    font.family: Ui.font
                                    wrapMode: Text.WordWrap
                                    maximumLineCount: 2
                                    elide: Text.ElideRight
                                    horizontalAlignment: Text.AlignHCenter
                                }
                            }
                            MouseArea { id: quickPress; anchors.fill: parent; onClicked: root.quickPlay(quick.modelData) }
                        }
                    }
                }
            }
        }
    }
}
