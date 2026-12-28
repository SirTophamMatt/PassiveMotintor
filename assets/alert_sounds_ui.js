// Clientside callbacks for the sidebar "Sounds" toggle (app/sound_alerts.py).
//
// The server sends the full set of currently-active alertable items each
// tick; this file decides which are NEW to this browser and plays one sound
// for the tick — the most urgent — so a burst of simultaneous changes is one
// alert, not a pile-up of overlapping ones.
(function () {
    // Most urgent first; also the order of SOUNDS in alert_sounds.js.
    var PRIORITY = ["emergency", "escalation", "pager", "advice", "system", "resolved"];
    function rank(s) { var i = PRIORITY.indexOf(s); return i < 0 ? 99 : i; }

    // null until the first snapshot after the page loads or sounds are
    // switched on: that snapshot only seeds, it never plays the backlog.
    var state = null;
    var volumeSeen = false;   // first volume call is the page load, not a drag

    var LOG_KEPT = 50;        // sounds kept in the "What played" list
    var LOG_ITEMS = 8;        // items spelled out per sound
    var LABELS = { emergency: "Emergency", escalation: "Escalation", pager: "Pager",
                   advice: "Advice", system: "Data problem", resolved: "Cleared" };
    var UNHEARD = { blocked: "Not heard: the browser was still blocking audio",
                    muted: "Not heard: volume was at 0" };

    // One log entry: the sound, and what set it off (`cause`) ahead of anything
    // else that arrived in the same update but was less urgent.
    function logEntry(sound, items, volume) {
        var ready = !!window.WDSounds && window.WDSounds.ready();
        items.sort(function (a, b) { return rank(a.sound) - rank(b.sound); });
        return {
            at: Date.now(), sound: sound,
            unheard: !ready ? "blocked" : (volume === 0 ? "muted" : null),
            more: Math.max(0, items.length - LOG_ITEMS),
            items: items.slice(0, LOG_ITEMS).map(function (e) {
                return { title: e.title, path: e.path, cause: e.sound === sound };
            })
        };
    }

    function el(type, className, children, extra) {
        return { namespace: "dash_html_components", type: type,
                 props: Object.assign({ className: className, children: children }, extra) };
    }

    // ▶ beside each category in the Settings panel: play that sound once.
    // Works with sounds switched off (that is when people want to learn
    // them); the click is the gesture that lets the browser start audio.
    document.addEventListener("click", function (e) {
        var btn = e.target.closest ? e.target.closest(".sound-play") : null;
        if (!btn || !window.WDSounds) { return; }
        e.preventDefault();
        e.stopPropagation();
        window.WDSounds.unlock();
        var name = btn.getAttribute("data-sound");
        setTimeout(function () { window.WDSounds.play(name); }, 60);
    }, true);

    window.dash_clientside = window.dash_clientside || {};
    window.dash_clientside.wdsound = {
        toggle: function (_n, enabled) {
            var on = !enabled;
            if (on && window.WDSounds) {
                // This click is the gesture the browser needs; a short
                // chime confirms audio really works on this device.
                window.WDSounds.unlock();
                setTimeout(function () { window.WDSounds.play("advice"); }, 60);
            }
            return on;
        },

        label: function (enabled) {
            return enabled
                ? ["🔊 Sounds on", "btn sound-btn sound-on"]
                : ["🔇 Sounds off", "btn sound-btn"];
        },

        // Settings and "What played" share one spot, so opening either closes
        // the other.
        panel: function (_s, _l, settingsCls, logCls) {
            var trig = window.dash_clientside.callback_context.triggered;
            var log = !!trig.length && trig[0].prop_id.indexOf("sound-log-btn") === 0;
            var HIDDEN = " sound-panel-hidden";
            var wasHidden = ((log ? logCls : settingsCls) || "").indexOf(HIDDEN) >= 0;
            return ["sound-panel" + (!log && wasHidden ? "" : HIDDEN),
                    "sound-panel sound-log-panel" + (log && wasHidden ? "" : HIDDEN)];
        },

        renderLog: function (entries) {
            if (!entries || !entries.length) {
                return el("Div", "sound-log-empty", "Nothing has played in this tab yet. " +
                    "Test sounds (▶, volume, switching on) are not listed.");
            }
            return entries.map(function (entry) {
                var when = new Date(entry.at).toLocaleString("en-AU", {
                    weekday: "short", hour: "2-digit", minute: "2-digit",
                    second: "2-digit", hour12: false });
                var rows = entry.items.map(function (item) {
                    var cls = "sound-log-item" + (item.cause ? "" : " sound-log-also");
                    var text = (item.cause ? "" : "Also new: ") + item.title;
                    return item.path
                        ? { namespace: "dash_core_components", type: "Link",
                            props: { href: item.path, className: cls, children: text } }
                        : el("Div", cls, text);
                });
                if (entry.more) {
                    rows.push(el("Div", "sound-log-item sound-log-also",
                                 "+" + entry.more + " more in the same update"));
                }
                if (entry.unheard) {
                    rows.push(el("Div", "sound-log-unheard", UNHEARD[entry.unheard]));
                }
                return el("Div", "sound-log-entry sound-log-" + entry.sound, [
                    el("Div", "sound-log-head", [
                        el("Span", "sound-log-kind", LABELS[entry.sound] || entry.sound),
                        el("Span", "sound-log-time", when)])
                ].concat(rows));
            });
        },

        // Slider is 0-100. Releasing it plays a short preview at the new
        // level, so "how loud is 60?" is answered by ear, not guesswork.
        volume: function (value) {
            var v = value == null ? 80 : value;
            if (window.WDSounds) {
                window.WDSounds.setVolume(v / 100);
                if (volumeSeen && window.WDSounds.ready()) { window.WDSounds.play("advice"); }
            }
            volumeSeen = true;
            return "Volume " + v + "%";
        },

        // `cats` is the list of enabled sound names from the Settings panel
        // (null before Dash has restored it = everything on). A switched-off
        // category is still marked SEEN, so turning it back on later does not
        // replay whatever arrived while it was off.
        // Returns [sound played, the log with that sound on top].
        onEvents: function (events, cats, log, volume) {
            var same = window.dash_clientside.no_update;
            if (!events) { state = null; return [null, same]; }
            var allowed = function (s) { return !cats || cats.indexOf(s) >= 0; };
            var active = {};
            events.forEach(function (e) { active[e.entity] = e; });
            if (!state) {
                state = { seen: {}, active: active };
                events.forEach(function (e) { state.seen[e.key] = true; });
                return [null, same];
            }
            var best = null, items = [];
            events.forEach(function (e) {
                if (state.seen[e.key]) { return; }
                state.seen[e.key] = true;
                if (!allowed(e.sound)) { return; }
                items.push(e);
                if (best === null || rank(e.sound) < rank(best)) { best = e.sound; }
            });
            if (best === null && allowed("resolved")) {
                // Something ended: a resolvable entity that has left the set
                // entirely (a level change is a new key, not a resolution).
                for (var ent in state.active) {
                    var old = state.active[ent];
                    if (old.resolvable && !(ent in active)) {
                        best = "resolved";
                        items.push({ sound: best, path: old.path,
                                     title: "No longer active: " + old.title });
                    }
                }
            }
            state.active = active;
            if (!best) { return [null, same]; }
            var entry = logEntry(best, items, volume);    // before play() resumes audio
            if (window.WDSounds) { window.WDSounds.play(best); }
            return [best, [entry].concat(log || []).slice(0, LOG_KEPT)];
        }
    };
})();
