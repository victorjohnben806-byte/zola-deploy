/* Picks Night or Day before the page draws, so there is no flash of the wrong theme.
   "system" follows the phone or computer setting and switches with it. */
(function () {
    var KEY = "zola-theme";
    var mq = window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null;
    function pref() {
        try { return localStorage.getItem(KEY) || "system"; } catch (e) { return "system"; }
    }
    function resolve(p) {
        if (p === "light" || p === "dark") return p;
        return mq && mq.matches ? "light" : "dark";
    }
    function apply() {
        var p = pref(), t = resolve(p), root = document.documentElement;
        root.setAttribute("data-theme", t);
        root.setAttribute("data-theme-pref", p);
        var meta = document.querySelector('meta[name="theme-color"]');
        if (meta) meta.setAttribute("content", t === "light" ? "#F5F7FA" : "#0B1120");
    }
    apply();
    if (mq) {
        var onChange = function () { apply(); document.dispatchEvent(new CustomEvent("zola-theme")); };
        if (mq.addEventListener) mq.addEventListener("change", onChange); else if (mq.addListener) mq.addListener(onChange);
    }
    window.ZolaTheme = {
        get: pref,
        resolved: function () { return resolve(pref()); },
        set: function (p) {
            try { localStorage.setItem(KEY, p); } catch (e) { /* private mode: still applies for this visit */ }
            apply();
            document.dispatchEvent(new CustomEvent("zola-theme"));
        },
        cycle: function () {
            var order = ["system", "light", "dark"];
            var next = order[(order.indexOf(pref()) + 1) % order.length];
            this.set(next);
            return next;
        },
    };
})();
