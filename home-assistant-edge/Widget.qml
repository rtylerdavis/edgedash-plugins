import QtQuick
import QtQuick.Layouts
import EdgeDash

/*
 * Home Assistant: one tile shows one room's lights or one camera, whichever
 * was picked for it in the layout editor (`options.target`, "area:<id>" or
 * "camera:<entity id>").
 *
 * A room has a big switch for all of its lights and a button per light. A
 * tap changes the button at once and the backend confirms through Home
 * Assistant's own state change a moment later; if the command fails, the
 * button falls back to the real state and the reason shows for a while.
 * Dragging dims: sideways across a light's button for that light, up or
 * down on the room switch for the room's lit lights together.
 *
 * Under the room switch, for a room with lights that take a colour or a
 * white, the colour button opens the palette over the tile: the swatches
 * from the plugin settings, for the whole room or for one light. A swatch a
 * light cannot show is greyed out, and the backend leaves such lights out.
 *
 * A camera shows Home Assistant's snapshot, fetched again every few seconds
 * while the page is on screen. Two images take turns, so the picture never
 * blanks out while the next one loads.
 */
Item {
    id: root
    property var theme
    readonly property var moduleNames: ["home-assistant"]
    property var options: ({})
    property bool compact: false

    property var payload: null
    /** The room or camera this tile shows, null while it is not in the payload. */
    property var room: null
    property var camera: null

    readonly property string target: options && options.target ? String(options.target) : ""
    readonly property string kind: target.indexOf("area:") === 0 ? "room"
                                 : target.indexOf("camera:") === 0 ? "camera" : ""
    readonly property string targetId: kind !== "" ? target.slice(target.indexOf(":") + 1) : ""

    /**
     * entity id -> {on, brightness} we asked for, until Home Assistant
     * reports it. Without it a light would flick back to its old state for
     * the moment between the tap and Home Assistant's confirmation.
     */
    property var optimistic: ({})
    property int onCount: 0
    property int reachable: 0
    /** Lights the room switch can dim, and their average level while lit. */
    property int dimmableCount: 0
    property int roomLevel: 0
    property string failure: ""

    /** The lights a drag is moving, fixed when the finger goes down. */
    property var slideIds: []
    property int slideLevel: -1
    property int sentLevel: -1

    /** The palette from the plugin settings: {kind, rgb | kelvin, swatch, label}. */
    readonly property var swatches: payload && payload.palette ? payload.palette : []
    readonly property bool showColors: !(options && options.colors === false)
    /** Reachable lights that take colours, and ones that take whites. */
    property int colorCount: 0
    property int whiteCount: 0
    readonly property bool colorsShown: showColors && swatches.length > 0
                                        && (colorCount > 0 || whiteCount > 0)
    property bool paletteOpen: false
    /** "" for the whole room, or the one light the palette is for. */
    property string paletteTarget: ""
    /** The lights the palette can pick, [{id, name}], and whether its target takes each kind. */
    property var paletteLights: []
    property bool targetColors: false
    property bool targetWhites: false
    property int chosenSwatch: -1

    readonly property string message: {
        if (!payload) return tr("connecting", "Connecting to Home Assistant")
        if (payload.reason === "not_configured") return tr("not_configured", "")
        if (payload.available !== true) {
            if (payload.reason === "auth") return tr("auth_failed", "")
            if (payload.reason === "error")
                return tr("unreachable", "").replace("{reason}", payload.error || "")
            return tr("connecting", "Connecting to Home Assistant")
        }
        if (kind === "") return tr("pick_target", "")
        if (kind === "room" && !room) return tr("not_found", "").replace("{id}", targetId)
        if (kind === "camera" && !camera) return tr("not_found", "").replace("{id}", targetId)
        return ""
    }

    readonly property string title: {
        if (options && options.title) return String(options.title)
        if (room) return room.name
        if (camera) return camera.name
        return tr("title", "Home Assistant")
    }

    readonly property bool stale: payload !== null && payload.stale === true
    /** Too narrow for the title and the count side by side, a sliver at the edge. */
    readonly property bool narrow: width < 320

    function tr(key, fallback) {
        return bridge.tr("widget.home-assistant-edge." + key, fallback)
    }

    ListModel { id: lights }

    function receive(module, data) {
        payload = data
        room = null
        camera = null
        if (!data || data.available !== true) {
            rebuild([])
            return
        }
        var list = kind === "room" ? (data.rooms || []) : kind === "camera" ? (data.cameras || []) : []
        for (var i = 0; i < list.length; i++) {
            if (list[i].id === targetId) {
                if (kind === "room") room = list[i]
                else camera = list[i]
                break
            }
        }
        rebuild(room ? room.lights : [])
    }

    onTargetChanged: {
        paletteOpen = false
        if (payload) receive("home-assistant", payload)
    }

    function entry(light) {
        var held = optimistic[light.id]
        var on = held !== undefined ? held.on : light.on === true
        var level = held !== undefined && held.brightness !== undefined ? held.brightness
                    : (light.brightness || 0)
        return {
            "entityId": String(light.id),
            "name": String(light.name),
            "on": on,
            "available": light.available === true,
            "dimmable": light.dimmable === true,
            "brightness": on ? level : 0,
            "colors": light.colors === true,
            "whites": light.whites === true,
            "pending": false
        }
    }

    /** Has Home Assistant caught up with what we asked for? */
    function confirmed(held, light) {
        if (held.on !== (light.on === true)) return false
        if (!held.on || held.brightness === undefined) return true
        // Home Assistant keeps 0..255, so a percentage can come back one off.
        return Math.abs((light.brightness || 0) - held.brightness) <= 2
    }

    /*
     * Rebuild the buttons only when the set of lights changes. Otherwise
     * patch the values in place, or every state change anywhere in the room
     * would throw the buttons away while a finger is on one.
     */
    function rebuild(list) {
        var key = []
        for (var k = 0; k < list.length; k++) key.push(list[k].id)
        if (key.join("|") !== lightKey) {
            lights.clear()
            for (var n = 0; n < list.length; n++) lights.append(entry(list[n]))
            lightKey = key.join("|")
        } else {
            for (var i = 0; i < list.length; i++) {
                var next = entry(list[i])
                lights.setProperty(i, "on", next.on)
                lights.setProperty(i, "available", next.available)
                lights.setProperty(i, "dimmable", next.dimmable)
                lights.setProperty(i, "brightness", next.brightness)
                lights.setProperty(i, "colors", next.colors)
                lights.setProperty(i, "whites", next.whites)
                lights.setProperty(i, "name", next.name)
            }
        }
        // A light that now reports what we asked for needs holding no longer,
        // unless a finger is still dragging it: the next step is on its way.
        var held = optimistic, changed = false
        for (var j = 0; j < list.length; j++) {
            var id = list[j].id
            if (held[id] !== undefined && slideIds.indexOf(id) < 0 && confirmed(held[id], list[j])) {
                delete held[id]
                changed = true
            }
        }
        if (changed) optimistic = held
        recount()
    }
    property string lightKey: ""

    function recount() {
        var on = 0, up = 0, dim = 0, sum = 0, lit = 0, colors = 0, whites = 0
        var picks = [], key = []
        for (var i = 0; i < lights.count; i++) {
            var light = lights.get(i)
            if (!light.available) continue
            up++
            if (light.on) on++
            if (light.dimmable) {
                dim++
                if (light.on) { sum += light.brightness; lit++ }
            }
            if (light.colors) colors++
            if (light.whites) whites++
            if (light.colors || light.whites) {
                picks.push({ id: light.entityId, name: light.name })
                key.push(light.entityId + "=" + light.name)
            }
        }
        onCount = on
        reachable = up
        dimmableCount = dim
        roomLevel = lit > 0 ? Math.round(sum / lit) : 0
        colorCount = colors
        whiteCount = whites
        // A new list only when it changes: the chips are rebuilt from it,
        // and a state change elsewhere must not take one from under a finger.
        if (key.join("|") !== paletteKey) {
            paletteKey = key.join("|")
            paletteLights = picks
        }
        if (paletteTarget !== "" && key.join("|").indexOf(paletteTarget + "=") < 0)
            paletteTarget = ""
        targetCaps()
        if (paletteOpen && !colorsShown) paletteOpen = false
    }
    property string paletteKey: ""

    function indexOf(entityId) {
        for (var i = 0; i < lights.count; i++)
            if (lights.get(i).entityId === entityId) return i
        return -1
    }

    // ---------------------------------------------------------- colours

    /** Whether the palette's target takes colours and whites, for greying out swatches. */
    function targetCaps() {
        if (paletteTarget === "") {
            targetColors = colorCount > 0
            targetWhites = whiteCount > 0
            return
        }
        var index = indexOf(paletteTarget)
        var light = index >= 0 ? lights.get(index) : null
        targetColors = light !== null && light.available && light.colors
        targetWhites = light !== null && light.available && light.whites
    }
    onPaletteTargetChanged: targetCaps()

    function openPalette() {
        if (!colorsShown || stale) return
        paletteTarget = ""
        chosenSwatch = -1
        targetCaps()
        paletteOpen = true
        paletteIdle.restart()
    }

    function closePalette() {
        paletteOpen = false
        paletteIdle.stop()
    }

    /**
     * What a swatch colours: the one light picked in the palette, or the
     * room's lit lights that can show it, all of those when none is lit.
     */
    function colorTargets(rgb) {
        var lit = [], all = []
        for (var i = 0; i < lights.count; i++) {
            var light = lights.get(i)
            if (!light.available) continue
            if (paletteTarget !== "" && light.entityId !== paletteTarget) continue
            if (rgb ? !light.colors : !light.whites) continue
            all.push(light.entityId)
            if (light.on) lit.push(light.entityId)
        }
        return paletteTarget === "" && lit.length > 0 ? lit : all
    }

    function applyColor(swatch, index) {
        var rgb = swatch.kind === "rgb"
        var ids = colorTargets(rgb)
        if (ids.length === 0 || stale) return
        chosenSwatch = index
        paletteIdle.restart()
        // A colour switches a light on; its level stays what it was.
        for (var i = 0; i < ids.length; i++) {
            var at = indexOf(ids[i])
            if (at >= 0) lights.setProperty(at, "on", true)
            hold(ids[i], true, undefined)
        }
        recount()
        var body = { entity_ids: ids }
        if (rgb) body.rgb = swatch.rgb
        else body.kelvin = swatch.kelvin
        send("color", body, null)
    }

    /** The palette closes by itself once nobody has touched it for a while. */
    Timer {
        id: paletteIdle
        interval: 15000
        onTriggered: root.paletteOpen = false
    }

    function hold(entityId, on, brightness) {
        var held = optimistic
        held[entityId] = { on: on, brightness: brightness }
        optimistic = held
        forget.restart()
    }

    // ---------------------------------------------------------- dragging

    /**
     * What the room switch dims: the lit lights, so a drag does not wake
     * the ones that were left off; all of them when the room is dark.
     */
    function roomSlideTargets() {
        var lit = [], all = []
        for (var i = 0; i < lights.count; i++) {
            var light = lights.get(i)
            if (!light.available || !light.dimmable) continue
            all.push(light.entityId)
            if (light.on) lit.push(light.entityId)
        }
        return lit.length > 0 ? lit : all
    }

    function beginSlide(ids) {
        slideIds = ids
        slideLevel = -1
        sentLevel = -1
        slideTimer.start()
    }

    function slide(level) {
        level = Math.max(0, Math.min(100, Math.round(level)))
        if (level === slideLevel) return
        slideLevel = level
        for (var i = 0; i < slideIds.length; i++) {
            var index = indexOf(slideIds[i])
            if (index < 0) continue
            lights.setProperty(index, "on", level > 0)
            lights.setProperty(index, "brightness", level)
            hold(slideIds[i], level > 0, level)
        }
        recount()
    }

    /** One command per step of the timer, not one per pixel. */
    function flushSlide() {
        if (slideLevel < 0 || slideLevel === sentLevel || slideIds.length === 0) return
        sentLevel = slideLevel
        send("brightness", { entity_ids: slideIds, brightness: slideLevel }, null)
    }

    function endSlide() {
        slideTimer.stop()
        flushSlide()
        slideIds = []
        slideLevel = -1
    }

    Timer {
        id: slideTimer
        interval: 250
        repeat: true
        onTriggered: root.flushSlide()
    }

    Timer {
        id: forget
        interval: 6000
        onTriggered: {
            root.optimistic = ({})
            if (root.payload) root.receive("home-assistant", root.payload)
        }
    }

    Timer {
        id: clearFailure
        interval: 4000
        onTriggered: root.failure = ""
    }

    function send(action, body, onDone) {
        var xhr = new XMLHttpRequest()
        xhr.open("POST", bridge.api + "/api/modules/home-assistant/command/" + action)
        xhr.setRequestHeader("Content-Type", "application/json")
        xhr.onreadystatechange = function () {
            if (xhr.readyState !== XMLHttpRequest.DONE) return
            var answer = {}
            try { answer = JSON.parse(xhr.responseText) } catch (e) { answer = {} }
            var ok = xhr.status >= 200 && xhr.status < 300 && answer.ok === true
            if (!ok) {
                root.failure = answer.error || answer.detail || ("HTTP " + xhr.status)
                clearFailure.restart()
                root.optimistic = ({})
                if (root.payload) root.receive("home-assistant", root.payload)
            }
            if (onDone) onDone(ok)
        }
        xhr.send(JSON.stringify(body))
    }

    function switchLight(index) {
        var light = lights.get(index)
        if (!light.available || stale) return
        var next = !light.on
        lights.setProperty(index, "on", next)
        lights.setProperty(index, "pending", true)
        // Switched on, a light comes back at its last level; Home Assistant says which.
        hold(light.entityId, next, undefined)
        recount()
        send("light", { entity_id: light.entityId, on: next }, function () {
            if (index < lights.count) lights.setProperty(index, "pending", false)
        })
    }

    function switchRoom() {
        if (!room || reachable === 0 || stale) return
        var next = onCount === 0
        for (var i = 0; i < lights.count; i++) {
            if (!lights.get(i).available) continue
            lights.setProperty(i, "on", next)
            hold(lights.get(i).entityId, next, undefined)
        }
        recount()
        roomBusy = true
        send("room", { area_id: room.id, on: next }, function () { roomBusy = false })
    }
    property bool roomBusy: false

    // ------------------------------------------------------------------ view

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        RowLayout {
            visible: !(root.compact && root.kind === "camera" && root.message === "")
            Layout.fillWidth: true
            Layout.bottomMargin: Style.headingBottom
            spacing: 10

            Heading {
                theme: root.theme
                label: root.title
                Layout.fillWidth: true
            }
            Text {
                visible: root.stale
                text: root.tr("offline", "offline")
                color: Ui.warn
                font.pixelSize: Style.subSize
                font.family: Ui.font
            }
            Text {
                // On a narrow tile the count moves into the switch, so the
                // title keeps the width.
                visible: !root.stale && root.message === "" && root.kind === "room" && !root.narrow
                text: root.reachable === 0 ? root.tr("unreachable_room", "")
                      : root.tr("room_count", "{on} of {total} on")
                            .replace("{on}", root.onCount).replace("{total}", root.reachable)
                color: Ui.muted
                font.pixelSize: Style.subSize
                font.family: Ui.font
            }
            Text {
                visible: !root.stale && root.message === "" && root.kind === "camera"
                         && root.camera !== null
                text: root.camera ? root.camera.state : ""
                color: Ui.muted
                font.pixelSize: Style.subSize
                font.family: Ui.font
            }
        }

        // Shown in place of the content: setup, connection, a missing target.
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

        Loader {
            active: root.message === "" && root.kind === "room"
            visible: active
            Layout.fillWidth: true
            Layout.fillHeight: true
            sourceComponent: roomView
        }

        Loader {
            active: root.message === "" && root.kind === "camera"
            visible: active
            Layout.fillWidth: true
            Layout.fillHeight: true
            sourceComponent: cameraView
        }

        Text {
            visible: root.failure !== ""
            text: root.failure
            color: Ui.bad
            font.pixelSize: 14
            font.family: Ui.font
            elide: Text.ElideRight
            horizontalAlignment: Text.AlignHCenter
            Layout.fillWidth: true
            Layout.topMargin: 4
        }
    }

    // ------------------------------------------------------------- a room

    Component {
        id: roomView

        Item {
            RowLayout {
                anchors.fill: parent
                spacing: 10

                ColumnLayout {
                    Layout.fillHeight: true
                    Layout.fillWidth: root.compact
                    Layout.preferredWidth: root.compact ? -1 : Math.min(220, Math.max(140, height * 1.1))
                    spacing: 8

                    // The switch for the whole room: a tap switches every light, a
                    // drag up or down dims the lit ones together.
                    Rectangle {
                        id: master
                        readonly property bool lit: root.onCount > 0
                        readonly property bool sliding: masterPress.sliding
                        readonly property bool canDim: root.dimmableCount > 0 && !root.stale
                        readonly property int level: root.slideLevel >= 0 && sliding ? root.slideLevel : root.roomLevel
                        Layout.fillHeight: true
                        Layout.fillWidth: true
                        radius: Ui.corner
                        color: masterPress.pressed && !sliding ? Ui.pressed
                               : lit ? Qt.alpha(Ui.accent, 0.08) : Ui.surface
                        border.width: 1
                        border.color: root.roomBusy ? Ui.warn : lit ? Qt.alpha(Ui.accent, 0.6) : Ui.border
                        opacity: root.reachable > 0 && !root.stale ? 1 : 0.45

                        // The room's level, rising from the bottom. A room of plain
                        // on/off lights fills completely while any is on.
                        Rectangle {
                            visible: master.lit
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.bottom: parent.bottom
                            anchors.margins: 1
                            radius: Math.max(0, Ui.corner - 1)
                            height: Math.max(radius * 2, (parent.height - 2)
                                             * (root.dimmableCount > 0 ? master.level : 100) / 100)
                            color: Qt.alpha(Ui.accent, 0.2)
                        }

                        Column {
                            anchors.centerIn: parent
                            spacing: 6
                            Glyph {
                                anchors.horizontalCenter: parent.horizontalCenter
                                name: master.lit ? "bulb" : "bulb-off"
                                tint: master.lit ? Ui.accent : Ui.muted
                                size: Math.max(32, Math.min(64, master.height * 0.3))
                            }
                            Text {
                                anchors.horizontalCenter: parent.horizontalCenter
                                text: master.sliding ? master.level + "%"
                                      : master.lit ? root.tr("all_off", "Turn off") : root.tr("all_on", "Turn on")
                                color: master.lit ? Ui.accent : Ui.fg
                                font.pixelSize: master.sliding ? 24 : 17
                                font.weight: Font.DemiBold
                                font.family: Ui.font
                            }
                            Text {
                                anchors.horizontalCenter: parent.horizontalCenter
                                visible: !master.sliding && master.lit && root.dimmableCount > 0
                                text: master.level + "%"
                                color: Ui.muted
                                font.pixelSize: 14
                                font.family: Ui.font
                            }
                            Text {
                                anchors.horizontalCenter: parent.horizontalCenter
                                visible: root.narrow && !master.sliding
                                text: root.tr("room_count", "{on} of {total} on")
                                      .replace("{on}", root.onCount).replace("{total}", root.reachable)
                                color: Ui.muted
                                font.pixelSize: 13
                                font.family: Ui.font
                            }
                        }

                        MouseArea {
                            id: masterPress
                            anchors.fill: parent
                            property real startX: 0
                            property real startY: 0
                            property bool sliding: false
                            // Claimed only once the finger clearly goes up or down, and
                            // then held against a wobble. Until then a sideways swipe
                            // from here belongs to the pages. Bound rather than set:
                            // the press reads it before onPressed runs, so a value left
                            // over from the last drag would block the next swipe.
                            preventStealing: sliding

                            onPressed: function (mouse) {
                                startX = mouse.x
                                startY = mouse.y
                                sliding = false
                            }
                            onPositionChanged: function (mouse) {
                                if (!sliding) {
                                    if (!master.canDim) return
                                    var dx = Math.abs(mouse.x - startX), dy = Math.abs(mouse.y - startY)
                                    if (dy < 12 || dy <= dx) return
                                    var ids = root.roomSlideTargets()
                                    if (ids.length === 0) return
                                    sliding = true
                                    root.beginSlide(ids)
                                }
                                root.slide((1 - mouse.y / height) * 100)
                            }
                            onReleased: function (mouse) {
                                if (sliding) root.endSlide()
                                else if (Math.abs(mouse.x - startX) < 12 && Math.abs(mouse.y - startY) < 12)
                                    root.switchRoom()
                                sliding = false
                            }
                            onCanceled: {
                                if (sliding) root.endSlide()
                                sliding = false
                            }
                        }
                    }

                    // Opens the palette. Only for a room with lights that take a
                    // colour or a white, and only if the tile's options allow it.
                    Rectangle {
                        id: colorKey
                        visible: root.colorsShown
                        Layout.fillWidth: true
                        Layout.preferredHeight: Ui.touch
                        radius: Ui.corner
                        color: colorPress.pressed ? Ui.pressed
                               : root.paletteOpen ? Qt.alpha(Ui.accent, 0.08) : Ui.surface
                        border.width: 1
                        border.color: root.paletteOpen ? Qt.alpha(Ui.accent, 0.6) : Ui.border
                        opacity: root.stale ? 0.45 : 1

                        Row {
                            anchors.centerIn: parent
                            spacing: 8
                            Rainbow {
                                anchors.verticalCenter: parent.verticalCenter
                                width: 24
                                height: 24
                            }
                            Text {
                                visible: colorKey.width >= 110
                                anchors.verticalCenter: parent.verticalCenter
                                text: root.tr("colors", "Colour")
                                color: Ui.fg
                                font.pixelSize: 15
                                font.family: Ui.font
                            }
                        }

                        MouseArea {
                            id: colorPress
                            anchors.fill: parent
                            onClicked: root.paletteOpen ? root.closePalette() : root.openPalette()
                        }
                    }
                }

                // One button per light
                Flickable {
                    id: list
                    visible: !root.compact
                    clip: true
                    contentHeight: grid.height
                    boundsBehavior: Flickable.StopAtBounds
                    Layout.fillWidth: true
                    Layout.fillHeight: true

                    GridLayout {
                        id: grid
                        width: list.width
                        columns: Math.max(1, Math.floor((list.width + 8) / 188))
                        columnSpacing: 8
                        rowSpacing: 8

                        Repeater {
                            model: lights

                            // One light: a tap switches it, a drag sideways sets
                            // its level, from off at the left edge to full at the right.
                            Rectangle {
                                id: button
                                required property int index
                                required property string entityId
                                required property string name
                                required property bool on
                                required property bool available
                                required property bool dimmable
                                required property int brightness
                                required property bool pending
                                readonly property bool sliding: press.sliding

                                Layout.fillWidth: true
                                Layout.preferredHeight: 56
                                radius: Ui.corner
                                color: press.pressed && !sliding ? Ui.pressed
                                       : on ? Qt.alpha(Ui.accent, 0.06) : Ui.surface
                                border.width: 1
                                border.color: pending ? Ui.warn : on ? Qt.alpha(Ui.accent, 0.5) : Ui.border
                                opacity: available && !root.stale ? 1 : 0.4

                                // The level, filling from the left; a light without one fills whole.
                                Rectangle {
                                    visible: button.on
                                    anchors.left: parent.left
                                    anchors.top: parent.top
                                    anchors.bottom: parent.bottom
                                    anchors.margins: 1
                                    radius: Math.max(0, Ui.corner - 1)
                                    width: Math.max(radius * 2, (parent.width - 2)
                                                    * (button.dimmable ? button.brightness : 100) / 100)
                                    color: Qt.alpha(Ui.accent, 0.18)
                                }

                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: 12
                                    anchors.rightMargin: 12
                                    spacing: 10
                                    Glyph {
                                        name: button.on ? "bulb" : "bulb-off"
                                        tint: button.on ? Ui.accent : Ui.muted
                                        size: 22
                                    }
                                    Text {
                                        text: button.name
                                        color: button.on ? Ui.fg : Ui.muted
                                        font.pixelSize: 16
                                        font.weight: button.on ? Font.DemiBold : Font.Normal
                                        font.family: Ui.font
                                        elide: Text.ElideRight
                                        Layout.fillWidth: true
                                    }
                                    Text {
                                        visible: button.dimmable && button.on
                                        text: button.brightness + "%"
                                        color: button.sliding ? Ui.accent : Ui.muted
                                        font.pixelSize: 14
                                        font.weight: button.sliding ? Font.DemiBold : Font.Normal
                                        font.family: Ui.font
                                    }
                                }

                                MouseArea {
                                    id: press
                                    anchors.fill: parent
                                    property real startX: 0
                                    property real startY: 0
                                    property bool sliding: false
                                    property bool scrolling: false
                                    property real startContentY: 0
                                    property real startSceneY: 0
                                    // Held against the page swipe from the start, the way
                                    // the dashboard's own sliders are; waiting for the
                                    // direction would let a quick drag turn the page.
                                    // Bound, so it is right before the press reads it.
                                    preventStealing: button.dimmable && button.available && !root.stale

                                    function sceneY(mouse) { return mapToItem(null, mouse.x, mouse.y).y }

                                    onPressed: function (mouse) {
                                        startX = mouse.x
                                        startY = mouse.y
                                        sliding = false
                                        scrolling = false
                                        startContentY = list.contentY
                                        startSceneY = sceneY(mouse)
                                    }
                                    onPositionChanged: function (mouse) {
                                        if (scrolling) {
                                            // A claim cannot be handed to the list halfway,
                                            // so a vertical drag scrolls it from here.
                                            var top = Math.max(0, list.contentHeight - list.height)
                                            list.contentY = Math.max(0, Math.min(top,
                                                startContentY - (sceneY(mouse) - startSceneY)))
                                            return
                                        }
                                        if (!sliding) {
                                            if (!preventStealing) return
                                            var dx = Math.abs(mouse.x - startX), dy = Math.abs(mouse.y - startY)
                                            if (dy > 12 && dy > dx) { scrolling = true; return }
                                            if (dx < 12) return
                                            sliding = true
                                            root.beginSlide([button.entityId])
                                        }
                                        root.slide(mouse.x / width * 100)
                                    }
                                    onReleased: function (mouse) {
                                        if (sliding) root.endSlide()
                                        else if (!scrolling && Math.abs(mouse.x - startX) < 12
                                                 && Math.abs(mouse.y - startY) < 12)
                                            root.switchLight(button.index)
                                        sliding = false
                                        scrolling = false
                                    }
                                    onCanceled: {
                                        if (sliding) root.endSlide()
                                        sliding = false
                                        scrolling = false
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // The palette, over the room and within the tile.
            Rectangle {
                id: sheet
                anchors.fill: parent
                visible: root.paletteOpen
                z: 5
                radius: Ui.corner
                // Opaque, border included: the room's own edges lie right underneath.
                color: Qt.rgba(Ui.bg.r, Ui.bg.g, Ui.bg.b, 1)
                border.width: 1
                border.color: Qt.tint(color, Qt.alpha(Ui.accent, 0.5))
                /** Too narrow for the chips beside the close button: the palette is for the whole room. */
                readonly property bool tight: width < 220

                // A tap beside the swatches closes it, and nothing reaches the room below.
                MouseArea {
                    anchors.fill: parent
                    onClicked: root.closePalette()
                }

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 10
                    spacing: 10

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8

                        // Whole room, or one light. Only worth asking with more than one.
                        Flickable {
                            visible: !sheet.tight && root.paletteLights.length > 1
                            Layout.fillWidth: true
                            Layout.preferredHeight: 44
                            clip: true
                            contentWidth: chips.width
                            contentHeight: height
                            flickableDirection: Flickable.HorizontalFlick
                            boundsBehavior: Flickable.StopAtBounds
                            Row {
                                id: chips
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: 6
                                Chip {
                                    label: root.tr("colors_room", "Whole room")
                                    on: root.paletteTarget === ""
                                    onTapped: { root.paletteTarget = ""; root.chosenSwatch = -1; paletteIdle.restart() }
                                }
                                Repeater {
                                    model: root.paletteLights
                                    Chip {
                                        required property var modelData
                                        label: modelData.name
                                        on: root.paletteTarget === modelData.id
                                        onTapped: {
                                            root.paletteTarget = modelData.id
                                            root.chosenSwatch = -1
                                            paletteIdle.restart()
                                        }
                                    }
                                }
                            }
                        }
                        Text {
                            visible: !sheet.tight && root.paletteLights.length <= 1
                            text: root.paletteLights.length === 1 ? root.paletteLights[0].name
                                                                  : root.tr("colors", "Colour")
                            color: Ui.muted
                            font.pixelSize: 15
                            font.family: Ui.font
                            elide: Text.ElideRight
                            Layout.fillWidth: true
                        }
                        Item { visible: sheet.tight; Layout.fillWidth: true }
                        IconButton {
                            icon: "x"
                            tint: Ui.muted
                            onTapped: root.closePalette()
                        }
                    }

                    Flickable {
                        id: swatchArea
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        contentWidth: width
                        contentHeight: Math.max(height, swatchFlow.height)
                        flickableDirection: Flickable.VerticalFlick
                        boundsBehavior: Flickable.StopAtBounds

                        readonly property int gap: width < 150 ? 8 : 12
                        readonly property int count: Math.max(1, root.swatches.length)
                        /**
                         * The biggest swatch that fits them all, never wider than the
                         * palette, and not under a finger's width; past that they scroll.
                         */
                        readonly property int smallest: Math.max(1, Math.min(Ui.touch, Math.floor(width)))
                        readonly property int size: {
                            for (var s = Math.min(88, Math.floor(width)); s > smallest; s -= 2) {
                                var columns = Math.max(1, Math.floor((width + gap) / (s + gap)))
                                if (Math.ceil(count / columns) * (s + gap) - gap <= height) return s
                            }
                            return smallest
                        }
                        readonly property int columns: Math.max(1, Math.min(count,
                            Math.floor((width + gap) / (size + gap))))

                        // Centred, as a block: rows fill from the left.
                        Flow {
                            id: swatchFlow
                            width: swatchArea.columns * (swatchArea.size + swatchArea.gap) - swatchArea.gap
                            x: Math.max(0, (swatchArea.width - width) / 2)
                            y: Math.max(0, (swatchArea.height - height) / 2)
                            spacing: swatchArea.gap

                            Repeater {
                                model: root.swatches

                                Item {
                                    id: swatch
                                    required property var modelData
                                    required property int index
                                    readonly property bool usable: modelData.kind === "rgb"
                                                                   ? root.targetColors : root.targetWhites
                                    width: swatchArea.size
                                    height: swatchArea.size
                                    opacity: usable ? 1 : 0.25

                                    // The one just sent.
                                    Rectangle {
                                        visible: root.chosenSwatch === swatch.index
                                        anchors.fill: parent
                                        radius: width / 2
                                        color: "transparent"
                                        border.width: 2
                                        border.color: Ui.accent
                                    }
                                    Rectangle {
                                        anchors.fill: parent
                                        anchors.margins: 5
                                        radius: width / 2
                                        color: swatch.modelData.swatch
                                        border.width: 1
                                        border.color: Qt.alpha(Ui.fg, 0.25)
                                        scale: swatchPress.pressed && swatch.usable ? 0.9 : 1
                                        Behavior on scale { NumberAnimation { duration: 80 } }

                                        // A white says which: 2700K and 6500K look much the same at this size.
                                        Text {
                                            visible: swatch.modelData.kind === "kelvin"
                                            anchors.centerIn: parent
                                            text: swatch.modelData.label
                                            color: "#1a1a1a"
                                            font.pixelSize: Math.max(11, Math.round(swatchArea.size * 0.16))
                                            font.weight: Font.DemiBold
                                            font.family: Ui.font
                                        }
                                    }
                                    MouseArea {
                                        id: swatchPress
                                        anchors.fill: parent
                                        onClicked: if (swatch.usable) root.applyColor(swatch.modelData, swatch.index)
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    /** A colour wheel for the colour button: the hues round the edge, white in the middle. */
    component Rainbow: Canvas {
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        onPaint: {
            var ctx = getContext("2d")
            ctx.reset()
            var r = Math.min(width, height) / 2
            if (r <= 0) return
            var x = width / 2, y = height / 2
            var hues = ctx.createConicalGradient(x, y, 0)
            var stops = ["#ff3b30", "#ff2df0", "#3b5bff", "#22d3ee", "#34d058", "#ffd60a", "#ff3b30"]
            for (var i = 0; i < stops.length; i++) hues.addColorStop(i / (stops.length - 1), stops[i])
            ctx.beginPath()
            ctx.arc(x, y, r - 0.5, 0, Math.PI * 2)
            ctx.fillStyle = hues
            ctx.fill()
            var core = ctx.createRadialGradient(x, y, 0, x, y, r)
            core.addColorStop(0, "rgba(255,255,255,0.95)")
            core.addColorStop(0.55, "rgba(255,255,255,0)")
            ctx.fillStyle = core
            ctx.fill()
        }
    }

    // ------------------------------------------------------------- a camera

    Component {
        id: cameraView

        Item {
            id: view
            clip: true

            readonly property string picture: {
                if (!root.camera || !root.camera.picture) return ""
                var path = String(root.camera.picture)
                return path.indexOf("http") === 0 ? path : root.payload.base_url + path
            }
            readonly property real seconds: {
                var value = Number(root.options && root.options.refresh)
                return value > 0 ? Math.max(0.5, value) : 2
            }
            /** Which image is in front, and which one is loading the next frame. */
            property int front: 0
            property int loading: -1
            property bool failed: false
            property bool hasFrame: false

            function fetch() {
                if (picture === "" || loading !== -1) return
                var url = picture + (picture.indexOf("?") >= 0 ? "&" : "?") + "_t=" + Date.now()
                loading = front === 0 ? 1 : 0
                if (loading === 0) imageA.source = url
                else imageB.source = url
            }

            function settled(which, status) {
                if (which !== loading) return
                if (status === Image.Ready) {
                    front = which
                    hasFrame = true
                    failed = false
                    loading = -1
                } else if (status === Image.Error) {
                    failed = true
                    loading = -1
                }
            }

            Image {
                id: imageA
                anchors.fill: parent
                fillMode: Image.PreserveAspectFit
                asynchronous: true
                cache: false
                sourceSize: Qt.size(view.width, view.height)
                visible: view.front === 0 && view.hasFrame
                onStatusChanged: view.settled(0, status)
            }
            Image {
                id: imageB
                anchors.fill: parent
                fillMode: Image.PreserveAspectFit
                asynchronous: true
                cache: false
                sourceSize: Qt.size(view.width, view.height)
                visible: view.front === 1 && view.hasFrame
                onStatusChanged: view.settled(1, status)
            }

            Column {
                visible: !view.hasFrame
                anchors.centerIn: parent
                spacing: 8
                Glyph {
                    anchors.horizontalCenter: parent.horizontalCenter
                    name: "video"
                    tint: Ui.muted
                    size: 36
                }
                Text {
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: root.camera && !root.camera.available ? root.tr("camera_unavailable", "")
                          : view.failed ? root.tr("camera_failed", "") : root.tr("camera_loading", "")
                    color: Ui.muted
                    font.pixelSize: 15
                    font.family: Ui.font
                }
            }

            // A dot in the corner while the last fetch failed but an older frame shows.
            Rectangle {
                visible: view.hasFrame && (view.failed || root.stale)
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: 8
                width: 12
                height: 12
                radius: 6
                color: Ui.warn
            }

            Timer {
                interval: view.seconds * 1000
                repeat: true
                triggeredOnStart: true
                // Not before the tile has its size: a later sourceSize change
                // would load the first picture a second time.
                running: root.visible && view.width > 0 && view.height > 0
                         && view.picture !== "" && root.camera !== null
                         && root.camera.available && !root.stale
                onTriggered: view.fetch()
            }

            // A tap fetches a frame at once.
            MouseArea {
                anchors.fill: parent
                onClicked: view.fetch()
            }
        }
    }
}
