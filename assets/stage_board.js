/* Stage board: Add / Remove / Clear buttons (app/pages/stage_wall.py).
   Delegated, because the incident list is re-rendered on every refresh. */
document.addEventListener("click", function (e) {
    var btn = e.target.closest && e.target.closest("[data-stage-action]");
    if (!btn || !window.dash_clientside || !window.dash_clientside.set_props) { return; }
    var pick = JSON.parse(btn.getAttribute("data-stage-pick") || "{}");
    window.dash_clientside.set_props("fiw-pick-click", {
        data: { action: btn.getAttribute("data-stage-action"),
                ids: pick.ids || [], name: pick.name || "", at: Date.now() }
    });
});
