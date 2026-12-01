import QtQuick
import QtQuick.Layouts
import EdgeDash

/*
 * Proxmox VE. One tile, five views picked in Configure (`view`):
 *
 *   overview  the host's CPU, memory and root disk, every guest as a chip,
 *             and the alerts that fit; side by side on a wide tile
 *   guests    every guest with its CPU, memory and disk
 *   guest     one guest (`guest`) in detail: its CPU over the last hour,
 *             memory, disk, traffic, its last backup, and power
 *   storage   the storage pools (or one, `storage`) and the physical disks
 *   alerts    everything the module found wrong, worst first
 *
 * Compact is one line: health, CPU, memory, how many guests run.
 *
 * A guest chip or row opens the same detail as the guest view, in a panel
 * over the tile. Power (start, shut down, reboot) asks first through the
 * window's confirm dialog, and shows the action as under way until Proxmox's
 * task has ended. The alerts arrive as facts and are worded here.
 */
Item {
    id: root
    property var theme
    readonly property var moduleNames: ["proxmox"]
    property var options: ({})
    property bool compact: false
    /** Set by the window: the shared confirm dialog. */
    property var confirm: null
    property var payload: null
    function receive(module, data) { payload = data }

    readonly property string view: compact ? "compact" : (options && options.view) || "overview"
    readonly property bool controls: !options || options.controls !== false
    readonly property bool ready: payload !== null && payload.available === true
    readonly property bool stale: ready && payload.stale === true
    readonly property var nodes: ready ? payload.nodes || [] : []
    readonly property var guests: ready ? (payload.guests || []).filter(function (g) { return !g.template }) : []
    readonly property var alerts: ready ? payload.alerts || [] : []
    readonly property var problems: alerts.filter(function (a) { return a.level !== "info" })
    readonly property string message: {
        if (!payload) return tr("connecting")
        if (payload.reason === "not_configured") return tr("not_configured")
        if (payload.reason === "permissions") return tr("no_permissions")
        if (payload.available !== true)
            return payload.reason === "auth" ? tr("auth_failed") : tr("unreachable").replace("{reason}", payload.error || "")
        return ""
    }
    readonly property int gap: 12
    /** What the tile's one picker chose: "guest:<vmid>" or "storage:<node>/<id>". */
    readonly property string target: options && options.target ? String(options.target) : ""
    readonly property string pickedGuest: target.indexOf("guest:") === 0 ? target.slice(6) : ""
    readonly property string pickedStorage: target.indexOf("storage:") === 0 ? target.slice(8) : ""
    /** How many of a guest's own samples make its last five minutes. */
    readonly property int recentSamples: ready && payload.recent_samples > 1 ? payload.recent_samples : 20

    function tr(key) { return bridge.tr("widget.proxmox." + key) }

    // -- formatting ----------------------------------------------------------

    function bytes(n) {
        n = Number(n) || 0
        var units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"], i = 0
        while (n >= 1024 && i < units.length - 1) { n /= 1024; i++ }
        return (n >= 100 || i === 0 ? Math.round(n) : n.toFixed(1)) + " " + units[i]
    }
    function rate(n) { return bytes(n) + "/s" }
    function pct(part, whole) { return whole > 0 ? Math.round(100 * part / whole) : 0 }
    function span(seconds) {
        var s = Math.max(0, Math.floor(Number(seconds) || 0))
        var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60)
        if (d > 0) return d + "d " + h + "h"
        if (h > 0) return h + "h " + m + "m"
        return m + "m"
    }
    function ago(ts) { return ts ? tr("ago").replace("{t}", span(Date.now() / 1000 - ts)) : "" }
    function guestLabel(g) { return (g.type === "lxc" ? "CT " : "VM ") + g.vmid + (g.name ? " · " + g.name : "") }
    function guestById(vmid) {
        var all = ready ? payload.guests || [] : []
        for (var i = 0; i < all.length; i++) if (all[i].vmid === vmid) return all[i]
        return null
    }
    function statusColour(g) {
        if (g.pending) return Ui.warn
        return g.status === "running" ? Ui.ok : g.status === "paused" ? Ui.warn : Ui.muted
    }
    /** The GPU's steady load: the two-minute average, or the latest reading until there is one. */
    function gpuLoad(gpu) {
        return gpu.busy_avg !== null && gpu.busy_avg !== undefined ? gpu.busy_avg : gpu.busy
    }
    /** The GPU bar's figures: the average and the latest reading, which swings with each burst. */
    function gpuValue(gpu) {
        var now = Math.round(gpu.busy * 100)
        if (gpu.busy_avg === null || gpu.busy_avg === undefined) return now + "%"
        return tr("gpu_value").replace("{avg}", Math.round(gpu.busy_avg * 100)).replace("{now}", now)
    }
    /** The GPU's engines in a line: video (Quick Sync), 3D, enhance. */
    function gpuEngines(gpu) {
        var e = gpu && gpu.engines ? gpu.engines : {}
        function p(v) { return Math.round((Number(v) || 0) * 100) }
        return tr("gpu_engines").replace("{video}", p(e["video"])).replace("{render}", p(e["render"]))
               .replace("{enhance}", p(e["video-enhance"]))
    }
    function levelColour(level) { return level === "bad" ? Ui.bad : level === "warn" ? Ui.warn : Ui.muted }
    function load(fraction) { return fraction >= 0.9 ? Ui.bad : fraction >= 0.75 ? Ui.warn : Ui.accent }
    function healthText() {
        var bad = problems.filter(function (a) { return a.level === "bad" }).length
        var warn = problems.length - bad
        if (bad > 0) return bad === 1 ? tr("problem") : tr("problems").replace("{n}", bad)
        if (warn > 0) return warn === 1 ? tr("warning") : tr("warnings").replace("{n}", warn)
        return tr("healthy")
    }
    function taskName(type) {
        var key = "widget.proxmox.task_" + type
        var text = bridge.tr(key)
        return text === key ? type : text
    }
    function alertText(a) {
        var guest = a.guest !== null && a.guest !== undefined ? guestById(a.guest) : null
        var who = guest ? guestLabel(guest) : (a.guest !== null && a.guest !== undefined ? String(a.guest) : "")
        switch (a.kind) {
        case "node_offline": return tr("alert_node_offline").replace("{node}", a.node)
        case "task":
            return tr(a.level === "warn" ? "alert_task_warn" : "alert_task")
                .replace("{task}", taskName(a.task)).replace("{guest}", who)
                .replace("{when}", ago(a.when)).replace("{status}", a.status).replace("  ", " ")
        case "backup_failed":
            return tr("alert_backup_failed").replace("{guest}", who).replace("{when}", ago(a.when))
                .replace("{status}", a.status || "").replace(/: $/, "")
        case "backup_old":
            return a.when ? tr("alert_backup_old").replace("{guest}", who).replace("{when}", ago(a.when))
                          : tr("alert_backup_none").replace("{guest}", who)
        case "storage_full":
            return tr("alert_storage_full").replace("{storage}", a.storage).replace("{percent}", a.percent)
        case "storage_down": return tr("alert_storage_down").replace("{storage}", a.storage)
        case "disk": return tr("alert_disk").replace("{dev}", a.dev).replace("{health}", a.health)
        case "updates": return tr("alert_updates").replace("{n}", a.count)
        }
        return a.kind
    }

    // -- power ---------------------------------------------------------------

    /** The last power request that failed, shown under the buttons for a while. */
    property string powerError: ""
    Timer { id: powerErrorTimer; interval: 6000; onTriggered: root.powerError = "" }

    function power(g, action) {
        var question = tr("confirm_" + action).replace("{guest}", guestLabel(g))
        if (confirm)
            confirm.ask(question, tr(action), action !== "start", function (ok) { if (ok) sendPower(g.vmid, action) })
        else
            sendPower(g.vmid, action)
    }
    function sendPower(vmid, action) {
        var xhr = new XMLHttpRequest()
        xhr.open("POST", bridge.api + "/api/modules/proxmox/command/power")
        xhr.setRequestHeader("Content-Type", "application/json")
        xhr.onreadystatechange = function () {
            if (xhr.readyState !== XMLHttpRequest.DONE) return
            if (xhr.status >= 200 && xhr.status < 300) return
            var reason = ""
            try { reason = JSON.parse(xhr.responseText).error || "" } catch (e) { reason = "" }
            root.powerError = tr("power_failed").replace("{action}", tr(action)).replace("{reason}", reason || ("HTTP " + xhr.status))
            powerErrorTimer.restart()
        }
        xhr.send(JSON.stringify({ "vmid": vmid, "action": action }))
    }

    // -- the views -----------------------------------------------------------

    Text {
        anchors.centerIn: parent
        width: parent.width - 24
        visible: root.message !== ""
        text: root.message
        color: Ui.muted
        font.pixelSize: 18
        font.family: Ui.font
        wrapMode: Text.WordWrap
        horizontalAlignment: Text.AlignHCenter
    }

    // Compact: one line.
    RowLayout {
        anchors.fill: parent
        visible: root.ready && root.view === "compact"
        spacing: 14
        Dot { colour: root.problems.length ? root.levelColour(root.problems[0].level) : Ui.ok; size: 12 }
        Text {
            text: root.nodes.length ? root.nodes[0].name : "Proxmox"
            color: Ui.fg; font.pixelSize: 18; font.weight: Font.DemiBold; font.family: Ui.font
        }
        Text {
            Layout.fillWidth: true
            elide: Text.ElideRight
            text: {
                if (!root.nodes.length) return ""
                var n = root.nodes[0]
                return root.tr("cpu") + " " + Math.round(n.cpu * 100) + "%  ·  " + root.tr("memory") + " "
                       + root.pct(n.mem, n.maxmem) + "%  ·  "
                       + (n.gpu ? root.tr("gpu") + " " + Math.round(root.gpuLoad(n.gpu) * 100) + "%  ·  " : "")
                       + ""
                       + root.tr("guests_running").replace("{running}", root.payload.counts.running)
                             .replace("{total}", root.payload.counts.guests)
            }
            color: Ui.muted; font.pixelSize: 16; font.family: Ui.font
        }
        Text {
            visible: root.problems.length > 0
            text: root.healthText()
            color: root.problems.length ? root.levelColour(root.problems[0].level) : Ui.ok
            font.pixelSize: 16; font.weight: Font.DemiBold; font.family: Ui.font
        }
    }

    ColumnLayout {
        anchors.fill: parent
        visible: root.ready && root.view !== "compact"
        spacing: root.gap

        // The header: which host, and how it is.
        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            Glyph { name: "server-2"; tint: Ui.muted; size: 20 }
            Text {
                text: root.nodes.length === 1 ? root.nodes[0].name : "Proxmox"
                color: Ui.fg; font.pixelSize: 18; font.weight: Font.DemiBold; font.family: Ui.font
                font.capitalization: Font.AllUppercase; font.letterSpacing: 1.2
            }
            Text {
                visible: root.stale
                text: root.tr("stale").replace("{t}", root.ago(root.payload ? root.payload.fetched_at : 0))
                color: Ui.warn; font.pixelSize: 14; font.family: Ui.font
            }
            Item { Layout.fillWidth: true }
            Rectangle {
                implicitWidth: healthRow.implicitWidth + 20
                implicitHeight: 28
                radius: Ui.pill(height)
                color: Qt.alpha(root.problems.length ? root.levelColour(root.problems[0].level) : Ui.ok, 0.15)
                Row {
                    id: healthRow
                    anchors.centerIn: parent
                    spacing: 7
                    Dot {
                        anchors.verticalCenter: parent.verticalCenter
                        colour: root.problems.length ? root.levelColour(root.problems[0].level) : Ui.ok
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: root.healthText()
                        color: Ui.fg; font.pixelSize: 15; font.family: Ui.font
                    }
                }
            }
        }

        Loader {
            Layout.fillWidth: true
            Layout.fillHeight: true
            // Only with data: the views read the payload's parts straight away.
            active: root.ready
            sourceComponent: root.view === "guests" ? guestsView
                           : root.view === "guest" ? guestView
                           : root.view === "storage" ? storageView
                           : root.view === "alerts" ? alertsView
                           : overviewView
        }
    }

    // -- overview ------------------------------------------------------------

    Component {
        id: overviewView
        Item {
            id: ov
            readonly property bool wide: width >= 1.5 * height && width >= 700
            GridLayout {
                anchors.fill: parent
                columns: ov.wide ? 2 : 1
                columnSpacing: 18
                rowSpacing: root.gap

                ColumnLayout {
                    // Side by side the alerts take what is left; stacked, both fill.
                    Layout.fillWidth: !ov.wide
                    Layout.fillHeight: ov.wide
                    Layout.preferredWidth: ov.wide ? ov.width * 0.56 : -1
                    spacing: 10
                    // By count, not by list: each poll's payload is a new list,
                    // and a list model would build every block anew, its bars
                    // growing again from nothing. This way they stay, and move.
                    Repeater {
                        model: root.nodes.length
                        delegate: HostBlock { required property int index; host: root.nodes[index]; Layout.fillWidth: true }
                    }
                    SectionHeader {
                        Layout.fillWidth: true
                        text: root.tr("guests") + "  ·  " + root.tr("guests_running")
                              .replace("{running}", root.payload.counts.running).replace("{total}", root.payload.counts.guests)
                    }
                    // Scrolls when the guests outgrow a short tile.
                    Flickable {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.preferredHeight: chips.implicitHeight
                        Layout.minimumHeight: Math.min(chips.implicitHeight, 40)
                        clip: true
                        contentHeight: chips.implicitHeight
                        interactive: contentHeight > height
                        boundsBehavior: Flickable.StopAtBounds
                        Flow {
                            id: chips
                            width: parent.width
                            spacing: 8
                            Repeater {
                                model: root.guests.length
                                delegate: GuestChip {
                                    required property int index
                                    guest: root.guests[index]
                                    // Smaller on a short tile, so two rows fit.
                                    height: ov.height < 360 ? 38 : Ui.touch
                                }
                            }
                        }
                    }
                }

                AlertList {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    items: root.alerts
                }
            }
        }
    }

    // -- all guests ----------------------------------------------------------

    Component {
        id: guestsView
        Flickable {
            clip: true
            contentHeight: list.implicitHeight
            boundsBehavior: Flickable.StopAtBounds
            Column {
                id: list
                width: parent.width
                spacing: 8
                Repeater {
                    model: root.guests.length
                    delegate: GuestRow { required property int index; guest: root.guests[index]; width: list.width }
                }
            }
        }
    }

    // -- one guest -----------------------------------------------------------

    Component {
        id: guestView
        Item {
            readonly property var picked: root.pickedGuest !== "" ? root.guestById(Number(root.pickedGuest)) : null
            Text {
                anchors.centerIn: parent
                visible: parent.picked === null
                text: root.pickedGuest !== "" ? root.tr("guest_gone").replace("{id}", root.pickedGuest) : root.tr("no_guest")
                color: Ui.muted; font.pixelSize: 18; font.family: Ui.font
            }
            GuestPane {
                anchors.fill: parent
                visible: parent.picked !== null
                guest: parent.picked
            }
        }
    }

    // -- storage -------------------------------------------------------------

    Component {
        id: storageView
        Flickable {
            id: sv
            clip: true
            contentHeight: storageColumn.implicitHeight
            boundsBehavior: Flickable.StopAtBounds
            readonly property string picked: root.pickedStorage
            readonly property var pools: (root.payload.storages || []).filter(function (s) {
                return picked === "" || s.node + "/" + s.id === picked
            })
            readonly property var disks: picked === "" ? root.payload.disks || [] : []
            Column {
                id: storageColumn
                width: parent.width
                spacing: 10
                Repeater {
                    model: sv.pools.length
                    delegate: Bar {
                        required property int index
                        readonly property var modelData: sv.pools[index]
                        width: storageColumn.width
                        label: modelData.id
                        detail: modelData.type + (modelData.shared ? " · shared" : "") + "  ·  " + modelData.content.join(", ")
                        value: modelData.status !== "available" ? root.tr("alert_storage_down").replace("{storage}", "").trim()
                               : root.bytes(modelData.used) + " / " + root.bytes(modelData.total)
                        fraction: modelData.total > 0 ? modelData.used / modelData.total : 0
                        tint: modelData.status !== "available" ? Ui.bad
                              : modelData.total > 0 && modelData.used / modelData.total * 100 >= root.payload.settings.storage_warn
                                ? (modelData.used / modelData.total >= 0.95 ? Ui.bad : Ui.warn) : Ui.accent
                    }
                }
                SectionHeader {
                    width: storageColumn.width
                    visible: sv.picked === "" && (root.payload.disks || []).length > 0
                    text: root.tr("disks")
                }
                Repeater {
                    model: sv.disks.length
                    delegate: RowLayout {
                        required property int index
                        readonly property var modelData: sv.disks[index]
                        readonly property bool healthy: ["PASSED", "OK"].indexOf(String(modelData.health).toUpperCase()) >= 0
                        width: storageColumn.width
                        spacing: 10
                        Glyph { name: "device-sd-card"; tint: Ui.muted; size: 18 }
                        Text {
                            Layout.fillWidth: true
                            elide: Text.ElideRight
                            text: modelData.dev + "  " + modelData.model
                            color: Ui.fg; font.pixelSize: 15; font.family: Ui.font
                        }
                        Text {
                            text: root.bytes(modelData.size)
                                  + (modelData.wearout !== null && modelData.wearout !== undefined
                                     ? "  ·  " + root.tr("wearout").replace("{n}", modelData.wearout) : "")
                            color: Ui.muted; font.pixelSize: 14; font.family: Ui.font
                        }
                        Text {
                            text: modelData.health
                            color: parent.healthy ? Ui.ok : String(modelData.health).toUpperCase() === "UNKNOWN" ? Ui.muted : Ui.bad
                            font.pixelSize: 14; font.weight: Font.DemiBold; font.family: Ui.font
                        }
                    }
                }
            }
        }
    }

    // -- alerts --------------------------------------------------------------

    Component {
        id: alertsView
        AlertList { items: root.alerts; showAll: true }
    }

    // -- the guest panel, over the tile ---------------------------------------

    /** The guest whose detail is open over the tile, by vmid; -1: none. */
    property int openGuest: -1
    /*
     * The guest the panel shows: set on opening and kept while it fades out,
     * so the panel does not empty out as it closes.
     */
    property int shownGuest: -1
    onOpenGuestChanged: if (openGuest >= 0) shownGuest = openGuest
    onVisibleChanged: if (!visible) openGuest = -1

    Rectangle {
        id: panel
        anchors.fill: parent
        z: 90
        visible: opacity > 0
        opacity: root.openGuest >= 0 ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: 140 } }
        radius: Math.max(Ui.corner, 6)
        // Opaque, border included: the tile's own content lies right underneath.
        color: Qt.tint(Qt.rgba(Ui.bg.r, Ui.bg.g, Ui.bg.b, 1), Ui.surface)
        border.width: 1
        border.color: Qt.tint(color, Ui.border)
        // Nothing reaches the tile below.
        MouseArea { anchors.fill: parent }
        GuestPane {
            anchors.fill: parent
            anchors.margins: 10
            guest: root.shownGuest >= 0 ? root.guestById(root.shownGuest) : null
            closable: true
            visible: guest !== null
        }
    }

    // -- building blocks -----------------------------------------------------

    component Dot: Rectangle {
        property color colour: Ui.ok
        property int size: 10
        implicitWidth: size
        implicitHeight: size
        radius: size / 2
        color: colour
    }

    /** A labelled bar: what, how much, and the fill. */
    component Bar: Item {
        id: bar
        property string label: ""
        property string detail: ""
        property string value: ""
        property real fraction: 0
        property color tint: Ui.accent
        implicitHeight: barLabels.implicitHeight + 6 + 8
        RowLayout {
            id: barLabels
            width: parent.width
            spacing: 8
            Text { text: bar.label; color: Ui.fg; font.pixelSize: 15; font.weight: Font.Medium; font.family: Ui.font }
            Text {
                Layout.fillWidth: true
                text: bar.detail
                elide: Text.ElideRight
                color: Ui.muted; font.pixelSize: 13; font.family: Ui.font
            }
            Text { text: bar.value; color: Ui.muted; font.pixelSize: 14; font.family: Ui.font }
        }
        Rectangle {
            y: barLabels.implicitHeight + 6
            width: parent.width
            height: 8
            radius: 4
            color: Ui.track
            Rectangle {
                width: Math.max(0, Math.min(1, bar.fraction)) * parent.width
                height: parent.height
                radius: 4
                color: bar.tint
                Behavior on width { NumberAnimation { duration: 300 } }
            }
        }
    }

    /** One node: CPU, memory, root disk, and the line under them. */
    component HostBlock: ColumnLayout {
        property var host: null
        spacing: 8
        Bar {
            Layout.fillWidth: true
            label: root.tr("cpu")
            detail: host ? Math.round(host.cores) + " cores" : ""
            value: host ? Math.round(host.cpu * 100) + "%" : ""
            fraction: host ? host.cpu : 0
            tint: root.load(host ? host.cpu : 0)
        }
        Bar {
            Layout.fillWidth: true
            label: root.tr("memory")
            value: host ? root.bytes(host.mem) + " / " + root.bytes(host.maxmem) : ""
            fraction: host && host.maxmem ? host.mem / host.maxmem : 0
            tint: root.load(host && host.maxmem ? host.mem / host.maxmem : 0)
        }
        Bar {
            Layout.fillWidth: true
            visible: host !== null && !!host.gpu
            label: root.tr("gpu")
            detail: host && host.gpu ? root.gpuEngines(host.gpu)
                    + (host.gpu.freq_mhz ? "  ·  " + root.tr("ghz").replace("{n}", (host.gpu.freq_mhz / 1000).toFixed(1)) : "") : ""
            value: host && host.gpu ? root.gpuValue(host.gpu) : ""
            fraction: host && host.gpu ? root.gpuLoad(host.gpu) : 0
            tint: root.load(host && host.gpu ? root.gpuLoad(host.gpu) : 0)
        }
        Bar {
            Layout.fillWidth: true
            label: root.tr("root")
            value: host ? root.bytes(host.rootfs) + " / " + root.bytes(host.maxrootfs) : ""
            fraction: host && host.maxrootfs ? host.rootfs / host.maxrootfs : 0
            tint: root.load(host && host.maxrootfs ? host.rootfs / host.maxrootfs : 0)
        }
        Text {
            Layout.fillWidth: true
            elide: Text.ElideRight
            visible: host !== null
            text: !host ? "" : (host.online ? "" : "OFFLINE  ·  ")
                  + root.tr("load") + " " + host.load.map(function (v) { return v.toFixed(2) }).join(" ")
                  + "  ·  " + root.tr("up").replace("{t}", root.span(host.uptime))
                  + (host.pve ? "  ·  " + host.pve.replace("pve-manager/", "PVE ") : "")
            color: Ui.muted; font.pixelSize: 14; font.family: Ui.font
        }
    }

    /** A guest at a glance; a tap opens its detail. */
    component GuestChip: Rectangle {
        id: chip
        property var guest: null
        width: chipRow.implicitWidth + 24
        height: Ui.touch
        radius: Ui.pill(height)
        color: tap.pressed ? Ui.pressed : Ui.surface
        border.width: 1
        border.color: Ui.border
        Row {
            id: chipRow
            anchors.centerIn: parent
            spacing: 8
            Dot { anchors.verticalCenter: parent.verticalCenter; colour: chip.guest ? root.statusColour(chip.guest) : Ui.muted }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: chip.guest ? chip.guest.vmid + " " + chip.guest.name : ""
                color: Ui.fg; font.pixelSize: 15; font.weight: Font.Medium; font.family: Ui.font
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                visible: chip.guest !== null && chip.guest.status === "running"
                text: chip.guest ? Math.round(chip.guest.cpu * 100) + "% · " + root.pct(chip.guest.mem, chip.guest.maxmem) + "%"
                      + (chip.guest.gpu ? " · " + root.tr("gpu") + " " + Math.round(chip.guest.gpu.busy * 100) + "%" : "") : ""
                color: Ui.muted; font.pixelSize: 13; font.family: Ui.font
            }
        }
        MouseArea { id: tap; anchors.fill: parent; onClicked: root.openGuest = chip.guest.vmid }
    }

    /** A guest in the list: name, state, and three small bars. */
    component GuestRow: Rectangle {
        id: row
        property var guest: null
        readonly property bool running: guest !== null && guest.status === "running"
        height: 64
        radius: Math.max(Ui.corner, 6)
        color: rowTap.pressed ? Ui.pressed : Ui.surface
        border.width: 1
        border.color: Ui.border
        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 14
            anchors.rightMargin: 14
            spacing: 14
            Dot { colour: row.guest ? root.statusColour(row.guest) : Ui.muted; size: 12 }
            ColumnLayout {
                // A fixed column: a layout with a filling child fills by default.
                Layout.fillWidth: false
                Layout.preferredWidth: Math.min(220, row.width * 0.3)
                spacing: 2
                Text {
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                    text: row.guest ? root.guestLabel(row.guest) : ""
                    color: Ui.fg; font.pixelSize: 16; font.weight: Font.Medium; font.family: Ui.font
                }
                Text {
                    text: !row.guest ? "" : row.guest.pending ? root.tr("busy_" + row.guest.pending)
                          : row.running ? root.tr("up").replace("{t}", root.span(row.guest.uptime))
                          : root.tr(row.guest.status === "paused" ? "paused" : "stopped")
                    color: row.guest && row.guest.pending ? Ui.warn : Ui.muted
                    font.pixelSize: 13; font.family: Ui.font
                }
            }
            Bar {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                visible: row.running
                label: root.tr("cpu")
                value: row.guest ? Math.round(row.guest.cpu * 100) + "%" : ""
                fraction: row.guest ? row.guest.cpu : 0
                tint: root.load(row.guest ? row.guest.cpu : 0)
            }
            Bar {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                visible: row.running
                label: root.tr("memory")
                value: row.guest ? root.pct(row.guest.mem, row.guest.maxmem) + "%" : ""
                fraction: row.guest && row.guest.maxmem ? row.guest.mem / row.guest.maxmem : 0
                tint: root.load(row.guest && row.guest.maxmem ? row.guest.mem / row.guest.maxmem : 0)
            }
            Bar {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                visible: row.running && !!row.guest.gpu
                label: root.tr("gpu")
                value: row.guest && row.guest.gpu ? Math.round(row.guest.gpu.busy * 100) + "%" : ""
                fraction: row.guest && row.guest.gpu ? row.guest.gpu.busy : 0
                tint: root.load(row.guest && row.guest.gpu ? row.guest.gpu.busy : 0)
            }
            Bar {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                visible: row.running && row.width > 700 && row.guest.disk > 0
                label: root.tr("disk")
                value: row.guest ? root.pct(row.guest.disk, row.guest.maxdisk) + "%" : ""
                fraction: row.guest && row.guest.maxdisk ? row.guest.disk / row.guest.maxdisk : 0
                tint: root.load(row.guest && row.guest.maxdisk ? row.guest.disk / row.guest.maxdisk : 0)
            }
            Item { Layout.fillWidth: true; visible: !row.running }
        }
        MouseArea { id: rowTap; anchors.fill: parent; onClicked: root.openGuest = row.guest.vmid }
    }

    /** The alerts, worst first, as many as fit (or all, scrolling). */
    component AlertList: Item {
        id: alertBox
        property var items: []
        property bool showAll: false
        readonly property int lineHeight: 30
        readonly property int fits: Math.max(1, Math.floor((height - 34) / lineHeight))
        readonly property var shown: showAll ? items : items.slice(0, items.length > fits ? fits - 1 : fits)
        ColumnLayout {
            anchors.fill: parent
            spacing: 4
            SectionHeader { Layout.fillWidth: true; text: root.tr("alerts") }
            RowLayout {
                visible: alertBox.items.length === 0
                spacing: 8
                Glyph { name: "circle-check"; tint: Ui.ok; size: 20 }
                Text { text: root.tr("all_clear"); color: Ui.muted; font.pixelSize: 16; font.family: Ui.font }
            }
            Flickable {
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                contentHeight: lines.implicitHeight
                interactive: alertBox.showAll
                boundsBehavior: Flickable.StopAtBounds
                Column {
                    id: lines
                    width: parent.width
                    Repeater {
                        model: alertBox.shown.length
                        delegate: RowLayout {
                            required property int index
                            readonly property var modelData: alertBox.shown[index]
                            width: lines.width
                            height: alertBox.lineHeight
                            spacing: 8
                            Glyph {
                                name: modelData.level === "bad" ? "circle-x" : modelData.level === "warn" ? "alert-triangle" : "info-circle"
                                tint: root.levelColour(modelData.level)
                                size: 18
                            }
                            Text {
                                Layout.fillWidth: true
                                elide: Text.ElideRight
                                text: root.alertText(modelData)
                                color: modelData.level === "info" ? Ui.muted : Ui.fg
                                font.pixelSize: 15; font.family: Ui.font
                            }
                        }
                    }
                    Text {
                        visible: !alertBox.showAll && alertBox.items.length > alertBox.shown.length
                        height: alertBox.lineHeight
                        verticalAlignment: Text.AlignVCenter
                        text: root.tr("more").replace("{n}", alertBox.items.length - alertBox.shown.length)
                        color: Ui.muted; font.pixelSize: 14; font.family: Ui.font
                    }
                }
            }
        }
    }

    /** One guest's detail, scrolling when the tile is too short for all of it. */
    component GuestPane: Flickable {
        id: pane
        property var guest: null
        property bool closable: false
        clip: true
        contentWidth: width
        contentHeight: detail.height
        flickableDirection: Flickable.VerticalFlick
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height + 1
        GuestDetail {
            id: detail
            width: pane.width
            height: Math.max(pane.height, implicitHeight)
            guest: pane.guest
            closable: pane.closable
            roomy: pane.height >= 420
        }
    }

    /** One guest in full: the guest view, and the panel over the tile. */
    component GuestDetail: ColumnLayout {
        id: gd
        property var guest: null
        property bool closable: false
        readonly property bool running: guest !== null && guest.status === "running"
        readonly property bool hasChart: running && (guest.cpu_recent || []).length > 1
        /** The bars and the chart side by side, or the chart under the bars. */
        readonly property bool wide: width >= 620
        /** Tall enough for the chart under the bars; a short, narrow tile leaves it out. */
        property bool roomy: true
        /*
         * Where start, shut down and reboot go: by the name with their words
         * when they fit there, as bare symbols by the name when only those
         * fit, and in a row underneath on a tile too narrow for either. By
         * the name saves a row, which a short tile needs.
         */
        readonly property real actionsWide: !guest || guest.pending ? 0
            : running ? shutdownWord.advanceWidth + rebootWord.advanceWidth + 2 * 70 + 10
            : guest.status === "stopped" ? startWord.advanceWidth + 70 : 0
        readonly property real actionsNarrow: !guest || guest.pending ? 0
            : running ? 2 * Ui.touch + 10 : guest.status === "stopped" ? Ui.touch : 0
        /** Dot, name, a little of the status line, and the close button. */
        readonly property real headerUsed: 12 + nameWord.advanceWidth + 90 + (closable ? Ui.touch : 0) + 5 * 10
        readonly property string actionsAt: !root.controls ? ""
            : width >= headerUsed + actionsWide ? "header"
            : width >= headerUsed + actionsNarrow ? "header-icons" : "footer"
        spacing: 8

        TextMetrics { id: nameWord; font.pixelSize: 20; font.weight: Font.DemiBold; font.family: Ui.font
                      text: gd.guest ? root.guestLabel(gd.guest) : "" }
        TextMetrics { id: startWord; font.pixelSize: 15; font.weight: Font.DemiBold; font.family: Ui.font
                      text: root.tr("start") }
        TextMetrics { id: shutdownWord; font.pixelSize: 15; font.weight: Font.DemiBold; font.family: Ui.font
                      text: root.tr("shutdown") }
        TextMetrics { id: rebootWord; font.pixelSize: 15; font.weight: Font.DemiBold; font.family: Ui.font
                      text: root.tr("reboot") }

        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            Dot { colour: gd.guest ? root.statusColour(gd.guest) : Ui.muted; size: 12 }
            Text {
                text: gd.guest ? root.guestLabel(gd.guest) : ""
                color: Ui.fg; font.pixelSize: 20; font.weight: Font.DemiBold; font.family: Ui.font
            }
            Text {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                elide: Text.ElideRight
                text: !gd.guest ? "" : gd.guest.pending ? root.tr("busy_" + gd.guest.pending)
                      : gd.running ? root.tr("up").replace("{t}", root.span(gd.guest.uptime))
                      : root.tr(gd.guest.status === "paused" ? "paused" : "stopped")
                color: gd.guest && gd.guest.pending ? Ui.warn : Ui.muted
                font.pixelSize: 15; font.family: Ui.font
            }
            PowerRow {
                visible: gd.guest !== null && gd.actionsAt.indexOf("header") === 0
                guest: gd.guest
                symbols: gd.actionsAt === "header-icons"
            }
            IconButton { visible: gd.closable; icon: "x"; onTapped: root.openGuest = -1 }
        }

        GridLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            columns: gd.wide ? 2 : 1
            columnSpacing: 18
            rowSpacing: 10

            // CPU, memory, GPU and disk, one under the other.
            ColumnLayout {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.alignment: Qt.AlignTop
                spacing: 6
                Bar {
                    Layout.fillWidth: true
                    label: root.tr("cpu")
                    detail: gd.guest ? Math.round(gd.guest.cores) + " cores" : ""
                    value: gd.guest ? Math.round(gd.guest.cpu * 100) + "%" : ""
                    fraction: gd.guest ? gd.guest.cpu : 0
                    tint: root.load(gd.guest ? gd.guest.cpu : 0)
                }
                Bar {
                    Layout.fillWidth: true
                    label: root.tr("memory")
                    value: gd.guest ? root.bytes(gd.guest.mem) + " / " + root.bytes(gd.guest.maxmem) : ""
                    fraction: gd.guest && gd.guest.maxmem ? gd.guest.mem / gd.guest.maxmem : 0
                    tint: root.load(gd.guest && gd.guest.maxmem ? gd.guest.mem / gd.guest.maxmem : 0)
                }
                Bar {
                    Layout.fillWidth: true
                    visible: gd.running && !!gd.guest.gpu
                    label: root.tr("gpu")
                    detail: gd.guest && gd.guest.gpu ? root.gpuEngines(gd.guest.gpu).split("  ·  ")[0] : ""
                    value: gd.guest && gd.guest.gpu ? Math.round(gd.guest.gpu.busy * 100) + "%" : ""
                    fraction: gd.guest && gd.guest.gpu ? gd.guest.gpu.busy : 0
                    tint: root.load(gd.guest && gd.guest.gpu ? gd.guest.gpu.busy : 0)
                }
                Bar {
                    Layout.fillWidth: true
                    label: root.tr("disk")
                    value: !gd.guest ? "" : gd.guest.disk > 0
                           ? root.bytes(gd.guest.disk) + " / " + root.bytes(gd.guest.maxdisk) : root.bytes(gd.guest.maxdisk)
                    fraction: gd.guest && gd.guest.maxdisk ? gd.guest.disk / gd.guest.maxdisk : 0
                    tint: root.load(gd.guest && gd.guest.maxdisk ? gd.guest.disk / gd.guest.maxdisk : 0)
                }
            }

            // The last five minutes of CPU, from the module's own samples.
            ColumnLayout {
                visible: gd.hasChart && (gd.wide || gd.roomy)
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredWidth: 1
                Layout.minimumHeight: 80
                spacing: 4
                Text {
                    text: root.tr("cpu_recent")
                    color: Ui.muted; font.pixelSize: 13; font.family: Ui.font
                }
                Chart {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    theme: root.theme
                    samples: root.recentSamples
                    maxValue: 100
                    series: gd.hasChart ? [{ values: gd.guest.cpu_recent.map(function (v) { return v * 100 }), color: Ui.accent }] : []
                    // Only the ends: five labels crowd a short chart.
                    tickFormat: function (v) { return v === 0 || v === 100 ? Math.round(v) + "%" : "" }
                }
            }
        }

        Text {
            Layout.fillWidth: true
            elide: Text.ElideRight
            text: {
                if (!gd.guest) return ""
                var parts = []
                if (gd.running && gd.guest.net.length === 2)
                    parts.push(root.tr("net") + " ↓ " + root.rate(gd.guest.net[0]) + "  ↑ " + root.rate(gd.guest.net[1]))
                if (gd.guest.backed_up)
                    parts.push(root.tr("backup_ago").replace("{t}", root.span(Date.now() / 1000 - gd.guest.backed_up)))
                else if (gd.guest.backed_up === null && gd.guest.in_backup_job === false) {}
                else if (gd.guest.in_backup_job) parts.push(root.tr("backup_never"))
                if (gd.guest.tags.length) parts.push(gd.guest.tags.join(", "))
                return parts.join("  ·  ")
            }
            color: Ui.muted; font.pixelSize: 14; font.family: Ui.font
        }

        PowerRow {
            Layout.fillWidth: true
            visible: gd.guest !== null && gd.actionsAt === "footer"
            guest: gd.guest
            footer: true
            symbols: gd.width < 360
        }
    }

    /** Start, shut down, reboot: what fits the guest's state, and how the last try went. */
    component PowerRow: RowLayout {
        id: pr
        property var guest: null
        /** Under the detail, with room for "busy" and the error; by the name, the status line says busy. */
        property bool footer: false
        /** Symbols without their words, where the words do not fit. The confirm dialog names the action. */
        property bool symbols: false
        readonly property bool canStart: guest !== null && !guest.pending && guest.status === "stopped"
        readonly property bool canStop: guest !== null && !guest.pending && guest.status === "running"
        spacing: 10
        ActionButton {
            visible: pr.canStart && !pr.symbols
            label: root.tr("start"); icon: "player-play"; filled: true
            onTapped: root.power(pr.guest, "start")
        }
        ActionButton {
            visible: pr.canStop && !pr.symbols
            label: root.tr("shutdown"); icon: "power"
            onTapped: root.power(pr.guest, "shutdown")
        }
        ActionButton {
            visible: pr.canStop && !pr.symbols
            label: root.tr("reboot"); icon: "rotate-clockwise"
            onTapped: root.power(pr.guest, "reboot")
        }
        IconButton {
            visible: pr.canStart && pr.symbols
            icon: "player-play"; tint: Ui.accent
            onTapped: root.power(pr.guest, "start")
        }
        IconButton {
            visible: pr.canStop && pr.symbols
            icon: "power"; tint: Ui.accent
            onTapped: root.power(pr.guest, "shutdown")
        }
        IconButton {
            visible: pr.canStop && pr.symbols
            icon: "rotate-clockwise"; tint: Ui.accent
            onTapped: root.power(pr.guest, "reboot")
        }
        Text {
            visible: pr.footer && pr.guest !== null && !!pr.guest.pending
            text: pr.guest && pr.guest.pending ? root.tr("busy_" + pr.guest.pending) + " …" : ""
            color: Ui.warn; font.pixelSize: 16; font.family: Ui.font
            SequentialAnimation on opacity {
                running: pr.footer && pr.guest !== null && !!pr.guest.pending
                loops: Animation.Infinite
                NumberAnimation { to: 0.4; duration: 600 }
                NumberAnimation { to: 1; duration: 600 }
            }
        }
        Item { visible: pr.footer; Layout.fillWidth: true }
        Text {
            visible: root.powerError !== ""
            text: root.powerError
            color: Ui.bad; font.pixelSize: 14; font.family: Ui.font
            elide: Text.ElideRight
            Layout.maximumWidth: pr.footer ? 360 : 240
        }
    }
}
