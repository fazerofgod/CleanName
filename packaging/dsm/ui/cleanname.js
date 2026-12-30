/* CleanName DSM window: an Ext window frame around its own DOM, drawn like the Mac app.
 * The API it speaks is cleanname.dsm.service (docs/DSM_API.md), through api.cgi.
 * Methods and state are prefixed "cn" so they cannot collide with Ext.Window or SYNO.SDS.AppWindow.
 * Server strings only ever reach the page through textContent / setAttribute: file names come from downloads. */
Ext.ns("SYNO.SDS.App.CleanName");

Ext.define("SYNO.SDS.App.CleanName.Instance", {
    extend: "SYNO.SDS.AppInstance",
    appWindowName: "SYNO.SDS.App.CleanName.MainWindow",
    constructor: function () {
        this.callParent(arguments);
    }
});

Ext.define("SYNO.SDS.App.CleanName.MainWindow", (function () {
    var API = "/webman/3rdparty/CleanName/api.cgi";
    var ROW_DEFAULTS = {folder: false, is_dir: false, count: 0, origin: "", folder_path: "", new_name: "", type: "",
        type_label: "", types: [], can_type: false, can_rename: false, checkable: false, checked: false,
        ignored: false, added: null, size: null, message: "", problems: []};
    var READS = {status: 1, browse: 1, items: 1, actions: 1, sizes: 1, cleanup: 1, quarantine: 1, history: 1,
        history_detail: 1, watch: 1, settings: 1, probe: 1};
    var PERMISSIONS = "A folder is missing or greyed? Control Panel > Shared Folder > Edit > Permissions > " +
        "System internal user > cleanname > Read/Write";
    var TMDB = "This product uses the TMDB API but is not endorsed or certified by TMDB.";
    var RED = {conflict: 1, error: 1, failed: 1};
    var KINDS = {apply: "Apply", undo: "Undo", cleanup: "Cleanup", empty_quarantine: "Empty Quarantine"};
    var MUTED = {unchanged: 1, excluded: 1};
    var STATUS_SETS = {
        to_rename: {ready: 1, review: 1, conflict: 1},
        ready: {ready: 1},
        review: {review: 1},
        problems: RED,
        unchanged: {unchanged: 1},
        excluded: {excluded: 1}
    };
    var PHASES = {
        starting: ["Reading folders…", "Reading", 0],
        scanning: ["Reading folders…", "Reading", 0],
        analyzing: ["Analyzing names…", "Analyzing", 1],
        "looking up": ["Looking up online…", "Looking up", 1],
        planning: ["Checking the plan…", "Checking the plan", 2],
        saving: ["Checking the plan…", "Saving", 2],
        applying: ["Renaming…", "Renaming", -1],
        undoing: ["Undoing…", "Undoing", -1],
        measuring: ["Measuring folders…", "Measuring", -1],
        cleaning: ["Cleaning…", "Cleaning", -1]
    };
    var STEPS = ["Read folders", "Analyze names", "Prepare the list"];
    var ROW = 36;

    /* Every selector below is written "§name" and becomes ".cn-app .name": DSM and Ext style bare tags. */
    var CSS = [
        ".cn-app{--window:#f5f5f7;--sidebar:#eeeef1;--base:#fff;--text:#1d1d1f;--dim:#69696b;--faint:#8c8c8f;" +
        "--sep:rgba(0,0,0,.1);--head:linear-gradient(#fcfcfd,#f1f1f4);--ctrl:linear-gradient(#fff,#f2f2f5);" +
        "--ctrlb:rgba(0,0,0,.14);--shadow:0 1px 1.5px rgba(0,0,0,.13);--rail:linear-gradient(#e2e2e7,#eaeaee);" +
        "--alt:rgba(0,0,0,.07);--accent:#007aff;--green:#34c759;--orange:#ff9500;--red:#ff3b30;" +
        "--pill:rgba(0,122,255,.16);" +
        "position:relative;overflow:hidden;box-sizing:border-box;display:flex;text-align:left;" +
        "background:var(--window);color:var(--text);font:13px/1.35 -apple-system,\"SF Pro Text\",\"Segoe UI\"," +
        "Roboto,Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased;user-select:none;" +
        "font-variant-numeric:tabular-nums;color-scheme:light}",
        "@media (prefers-color-scheme:dark){.cn-app{--window:#1e1e20;--sidebar:#232326;--base:#262629;" +
        "--text:#ececee;--dim:#a2a2a4;--faint:#88888b;--sep:rgba(255,255,255,.09);" +
        "--head:linear-gradient(#2a2a2d,#242427);--ctrl:linear-gradient(#4a4a4f,#3a3a3e);" +
        "--ctrlb:rgba(255,255,255,.1);--shadow:0 1px 1.5px rgba(0,0,0,.45);" +
        "--rail:linear-gradient(#29292c,#323235);--alt:rgba(255,255,255,.08);--accent:#0a84ff;" +
        "--green:#30d158;--orange:#ff9f0a;--red:#ff453a;--pill:rgba(10,132,255,.22);color-scheme:dark}}",
        ".cn-app *,.cn-app *:before,.cn-app *:after{box-sizing:border-box;margin:0;padding:0;border:0;" +
        "font:inherit;line-height:inherit;color:inherit;letter-spacing:normal;text-transform:none;" +
        "text-shadow:none;float:none;vertical-align:baseline;background:none}",
        ".cn-app svg{overflow:hidden;display:block;flex:none}",
        "§cn-grow{flex:1 1 0;min-width:0}",
        "§cn-row{display:flex;align-items:center;gap:8px;min-width:0}",
        "§cn-col{display:flex;flex-direction:column;min-width:0;min-height:0}",
        ".cn-app .cn-hidden{display:none!important}",
        "§cn-dim{color:var(--dim)}",
        "§cn-bad{color:var(--red)}",
        "§cn-b{font-weight:600}",
        "§cn-el{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}",
        "§cn-mid{display:flex;min-width:0;white-space:pre}",
        "§cn-mid>span:first-child{overflow:hidden;text-overflow:ellipsis;min-width:0}",
        "§cn-mid>span+span{flex:none}",
        /* controls */
        "§cn-btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;height:29px;" +
        "padding:0 14px;border-radius:8px;border:1px solid var(--ctrlb);background:var(--ctrl);" +
        "box-shadow:var(--shadow);white-space:nowrap;cursor:default;flex:none}",
        "§cn-btn:active{filter:brightness(.95)}",
        "§cn-btn:disabled{opacity:.45;box-shadow:none}",
        "§cn-icon{width:30px;padding:0}",
        "§cn-primary{background:linear-gradient(#2e8bff,#0a6cff);border-color:transparent;color:#fff;" +
        "font-weight:600;border-radius:15px;padding:0 16px;box-shadow:0 2px 4px rgba(10,108,255,.35)}",
        "§cn-primary:disabled{opacity:1;background:#c5cad2;color:#fff}",
        "§cn-danger{background:linear-gradient(#ff6259,#ff3b30);border-color:transparent;color:#fff;" +
        "font-weight:600}",
        "§cn-link{background:none;cursor:pointer;color:var(--accent);flex:none}",
        "§cn-select{-webkit-appearance:none;-moz-appearance:none;appearance:none;height:29px;" +
        "padding:0 24px 0 10px;border-radius:8px;border:1px solid var(--ctrlb);box-shadow:var(--shadow);" +
        "background:var(--ctrl);min-width:0;width:100%;text-overflow:ellipsis}",
        "§cn-sel-wrap{position:relative;display:flex;min-width:0}",
        "§cn-sel-wrap>svg{position:absolute;right:9px;top:9px;pointer-events:none}",
        "§cn-input{height:29px;padding:0 10px;border-radius:8px;border:1px solid var(--ctrlb);" +
        "background:var(--base);min-width:0;width:100%;user-select:text}",
        ".cn-app button:focus-visible,.cn-app select:focus-visible,.cn-app input:focus-visible," +
        ".cn-app [tabindex]:focus-visible{outline:2px solid var(--accent);outline-offset:1px}",
        "§cn-cb{width:16px;height:16px;border-radius:4px;border:1.3px solid var(--dim);flex:none;" +
        "display:inline-flex;align-items:center;justify-content:center;color:#fff;cursor:default}",
        "§cn-cb[aria-checked=true],§cn-cb[aria-checked=mixed]{background:var(--accent);" +
        "border-color:var(--accent)}",
        "§cn-cb:disabled{opacity:.4}",
        "§cn-seg{display:inline-flex;flex:none;padding:2px;border-radius:16px;background:var(--rail);" +
        "border:1px solid var(--ctrlb)}",
        "§cn-seg>button{height:25px;padding:0 11px;border-radius:13px;color:var(--dim);white-space:nowrap}",
        "§cn-seg>button[aria-pressed=true]{background:var(--ctrl);color:var(--text);box-shadow:var(--shadow)}",
        "§cn-pill{flex:none;min-width:22px;padding:0 6px;height:17px;border-radius:9px;text-align:center;" +
        "font-size:11px;font-weight:700;line-height:17px;background:var(--accent);color:#fff}",
        "§cn-pale{background:var(--pill);color:var(--accent)}",
        "@keyframes cn-spin{to{transform:rotate(360deg)}}",
        "@keyframes cn-slide{from{left:-35%}to{left:100%}}",
        "§cn-spin{width:14px;height:14px;flex:none;border-radius:50%;border:2px solid var(--sep);" +
        "border-top-color:var(--accent);animation:cn-spin .8s linear infinite}",
        "§cn-bar{position:relative;height:6px;border-radius:3px;background:var(--sep);overflow:hidden}",
        "§cn-bar>i{position:absolute;left:0;top:0;bottom:0;background:var(--accent);border-radius:3px;" +
        "transition:width .4s}",
        "§cn-bar.cn-ind>i{width:35%;animation:cn-slide 1.4s ease-in-out infinite;transition:none}",
        "@media (prefers-reduced-motion:reduce){.cn-app .cn-spin,.cn-app .cn-bar>i{animation:none;transition:none}" +
        ".cn-app .cn-bar.cn-ind>i{width:100%;left:0;opacity:.4}}",
        /* sidebar */
        "§cn-side{width:264px;flex:none;background:var(--sidebar);border-right:1px solid var(--sep);" +
        "padding:13px 16px 16px;gap:13px}",
        "§cn-search{position:relative;flex:1 1 0;min-width:80px}",
        "§cn-search>svg{position:absolute;left:8px;top:7px;color:var(--dim)}",
        "§cn-search>input{padding-left:30px;box-shadow:var(--shadow)}",
        "§cn-choose{display:flex;align-items:center;gap:10px;height:46px;flex:none;padding:0 14px;" +
        "border-radius:10px;border:1px solid var(--sep);text-align:left;cursor:pointer;width:100%}",
        "§cn-box{flex:1 1 0;border-radius:10px;border:1px solid var(--sep);padding:8px 8px 8px;gap:8px}",
        "§cn-short{flex:1 1 0;overflow:auto}",
        "§cn-item{display:flex;align-items:center;gap:8px;width:100%;height:32px;padding:0 8px;" +
        "border-radius:8px;cursor:default;text-align:left}",
        "§cn-item[aria-selected=true]{background:linear-gradient(#2e8bff,#0a6cff);color:#fff}",
        "§cn-item[aria-selected=true] .cn-pill{background:#fff;color:var(--accent)}",
        "§cn-item[aria-selected=true] .cn-ok{color:#fff}",
        "§cn-item[aria-selected=true] .cn-spin{border-color:rgba(255,255,255,.35);border-top-color:#fff}",
        "§cn-item.cn-off{opacity:.45}",
        "§cn-ok{color:var(--green)}",
        /* header and footer */
        "§cn-main{flex:1 1 0}",
        "§cn-header{display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:12px 14px;flex:none;" +
        "background:var(--head);border-bottom:1px solid var(--sep)}",
        "§cn-filter{flex:10 1 114px;max-width:184px}",
        "§cn-spacer{flex:1 1 0}",
        ".cn-app.cn-mid-w .cn-extra{display:none}",
        ".cn-app.cn-small .cn-seg>button{padding:0 8px}",
        ".cn-app.cn-small .cn-primary{padding:0 12px}",
        "§cn-footer{position:relative;display:flex;align-items:center;gap:10px;height:52px;flex:none;" +
        "padding:0 20px;border-top:1px solid var(--sep);background:var(--sidebar);white-space:nowrap}",
        "§cn-footer>.cn-bar{position:absolute;left:0;right:0;top:-1px;height:2px;border-radius:0}",
        "§cn-counts{flex:0 1 auto;overflow:hidden;color:var(--dim)}",
        "§cn-counts button{text-decoration:underline;cursor:pointer}",
        /* lists */
        "§cn-view{flex:1 1 0;display:flex;flex-direction:column;min-height:0;position:relative}",
        "§cn-cols{display:flex;align-items:center;height:34px;flex:none;padding:0 14px 0 26px;" +
        "border-bottom:1px solid var(--sep);color:var(--dim);font-size:11.5px;font-weight:600}",
        "§cn-cols button{display:flex;align-items:center;gap:4px;cursor:pointer;font-weight:600}",
        "§cn-list{flex:1 1 0;overflow:auto;position:relative;min-height:0}",
        "§cn-list>div{position:relative}",
        "§cn-tr{position:absolute;left:6px;right:6px;height:36px;display:flex;align-items:center;" +
        "border-radius:8px;white-space:nowrap;cursor:default}",
        "§cn-tr.cn-alt{background:var(--alt)}",
        "§cn-tr.cn-group:before{content:\"\";position:absolute;left:4px;right:4px;top:0;height:1px;" +
        "background:var(--sep)}",
        "§cn-tr.cn-sel{background:linear-gradient(#2e8bff,#0a6cff);color:#fff}",
        "§cn-tr.cn-sel .cn-muted,§cn-tr.cn-sel .cn-dim,§cn-tr.cn-sel .cn-link{color:#fff}",
        "§cn-tr.cn-sel .cn-select,§cn-tr.cn-sel .cn-sel-wrap>svg,§cn-tr.cn-sel .cn-input{color:var(--text)}",
        "§cn-tr.cn-sel .cn-cb{border-color:#fff}",
        "§cn-tr.cn-sel .cn-pill{background:#fff;color:var(--accent)}",
        "§cn-muted{color:var(--faint);font-style:italic}",
        "§cn-c1{flex:1 1 0;min-width:0;display:flex;align-items:center;gap:9px;padding-right:12px}",
        "§cn-c2{flex:1 1 0;min-width:0;display:flex;align-items:center;gap:8px;padding-right:12px}",
        "§cn-c3{width:152px;flex:none;padding-right:8px}",
        "§cn-c4{width:138px;flex:none;padding-left:6px;overflow:hidden}",
        ".cn-app.cn-small .cn-c4{display:none}",
        ".cn-app.cn-tiny .cn-c3{display:none}",
        "§cn-twist{width:16px;height:20px;flex:none;display:inline-flex;align-items:center;" +
        "justify-content:center;cursor:pointer}",
        "§cn-banner{display:flex;align-items:center;gap:10px;margin:10px 20px 0;padding:8px 12px;flex:none;" +
        "border-radius:10px;border:1px solid rgba(255,149,0,.55);background:rgba(255,149,0,.14)}",
        "§cn-banner.cn-err{border-color:rgba(255,59,48,.55);background:rgba(255,59,48,.14)}",
        "§cn-empty{flex:1 1 0;display:flex;flex-direction:column;align-items:center;justify-content:center;" +
        "gap:12px;padding:30px;text-align:center;font-size:16px;color:var(--dim)}",
        "§cn-empty .cn-btn{font-size:13px;color:var(--text)}",
        "§cn-empty .cn-primary{color:#fff}",
        /* loader */
        "§cn-card{width:440px;max-width:100%;background:var(--base);border:1px solid var(--sep);" +
        "border-radius:14px;box-shadow:0 8px 30px rgba(0,0,0,.1);padding:22px 24px;display:flex;" +
        "flex-direction:column;gap:14px;text-align:left;color:var(--text);font-size:13px}",
        "§cn-card h2{font-size:17px;font-weight:600}",
        "§cn-steps{display:flex;gap:16px;list-style:none;color:var(--faint);font-size:12px}",
        "§cn-steps li.cn-now{color:var(--accent);font-weight:600}",
        "§cn-steps li.cn-done{color:var(--text)}",
        "§cn-figs{display:flex;gap:6px}",
        "§cn-figs>div{flex:1 1 0;min-width:0}",
        "§cn-figs b{display:block;font-size:17px;font-weight:600;white-space:nowrap}",
        "§cn-figs span{display:block;font-size:11px;color:var(--dim)}",
        /* sizes */
        "§cn-pad{padding:12px 20px 14px;gap:10px}",
        "§cn-chart{flex:1 1 0;min-width:0;min-height:0;position:relative}",
        "§cn-chart>svg{position:absolute;left:0;top:0;width:100%;height:100%}",
        "§cn-arc{stroke:var(--window);stroke-width:1.3;cursor:default}",
        "§cn-arc.cn-open{cursor:pointer}",
        "§cn-arc:hover{filter:brightness(1.15)}",
        "§cn-legend{width:270px;flex:none;overflow:auto}",
        ".cn-app.cn-small .cn-legend{width:200px}",
        "§cn-leg{display:block;width:100%;padding:6px 4px 8px;text-align:left;border-radius:6px}",
        "§cn-leg .cn-bar{height:4px;margin-top:7px}",
        /* actions */
        "§cn-tabs{display:flex;flex-wrap:wrap;gap:4px;justify-content:center}",
        "§cn-tabs>button{padding:6px 14px;border-radius:8px;color:var(--dim)}",
        "§cn-tabs>button[aria-selected=true]{background:var(--pill);color:var(--text)}",
        /* menus and sheets */
        "§cn-menu{position:absolute;z-index:30;min-width:180px;padding:5px;border-radius:10px;" +
        "background:var(--base);border:1px solid var(--ctrlb);box-shadow:0 8px 24px rgba(0,0,0,.24)}",
        "§cn-menu button{display:block;width:100%;text-align:left;padding:4px 12px;border-radius:6px;" +
        "white-space:nowrap}",
        "§cn-menu button:hover,§cn-menu button:focus{background:var(--accent);color:#fff;outline:none}",
        "§cn-menu button:disabled{color:var(--faint);background:none}",
        "§cn-menu hr{height:1px;background:var(--sep);margin:4px 8px}",
        "§cn-veil{position:absolute;left:0;top:0;right:0;bottom:0;z-index:20;display:flex;align-items:center;" +
        "justify-content:center;background:rgba(0,0,0,.28);padding:20px}",
        "§cn-sheet{display:flex;flex-direction:column;gap:12px;max-width:100%;max-height:100%;" +
        "padding:18px 20px 16px;border-radius:12px;background:var(--window);border:1px solid var(--ctrlb);" +
        "box-shadow:0 18px 50px rgba(0,0,0,.35)}",
        "§cn-sheet h2{font-size:16px;font-weight:700;flex:none}",
        "§cn-sheet>.cn-body{display:flex;flex-direction:column;gap:10px;min-height:0;overflow:auto;" +
        "flex:1 1 auto;padding:2px}",
        "§cn-sheet>.cn-foot{display:flex;flex-wrap:wrap;align-items:center;justify-content:flex-end;gap:8px;" +
        "flex:none}",
        "§cn-panel{background:var(--base);border:1px solid var(--sep);border-radius:8px;overflow:auto;" +
        "min-height:60px}",
        "§cn-fill{flex:1 1 0}",
        "§cn-line{display:flex;align-items:center;gap:8px;width:100%;min-height:30px;padding:3px 10px;" +
        "text-align:left;cursor:default}",
        "§cn-line[aria-selected=true]{background:var(--accent);color:#fff}",
        "§cn-line[aria-selected=true] .cn-dim,§cn-line[aria-selected=true] .cn-link{color:#fff}",
        "§cn-wrap{overflow-wrap:anywhere;white-space:pre-wrap;user-select:text}",
        "§cn-note{font-size:12px;color:var(--dim)}",
        "§cn-field{display:grid;grid-template-columns:150px minmax(0,1fr);gap:4px 12px;align-items:center}",
        "§cn-field>.cn-note{grid-column:2}",
        "§cn-nav{width:150px;flex:none;gap:2px}",
        "§cn-nav>button{text-align:left;padding:7px 12px;border-radius:8px}",
        "§cn-nav>button[aria-selected=true]{background:var(--accent);color:#fff}",
        "§cn-crumbs{display:flex;flex-wrap:wrap;gap:6px;color:var(--dim)}",
        "§cn-crumbs button{cursor:pointer}"
    ].join("").replace(/§/g, ".cn-app .");

    var ICONS = {
        gear: "M8 5.6a2.4 2.4 0 100 4.8 2.4 2.4 0 000-4.8zM6.8 1.5h2.4l.3 1.7 1.3.6 1.5-1 1.7 1.7-1 1.5.6 " +
            "1.3 1.7.3v2.4l-1.7.3-.6 1.3 1 1.5-1.7 1.7-1.5-1-1.3.6-.3 1.7H6.8l-.3-1.7-1.3-.6-1.5 1L2 " +
            "11.600l1-1.5-.6-1.3-1.7-.3V6.100l1.700-.3.600-1.300-1-1.500L3.700 1.300l1.500 1 1.300-.6z",
        search: "M7 2a5 5 0 100 10A5 5 0 007 2zm3.6 8.600L14 14",
        plus: "M8 3v10M3 8h10", minus: "M3 8h10", down: "M4 6l4 4 4-4", right: "M6 4l4 4-4 4",
        check: "M3.5 8.500l3 3 6-7", dash: "M4 8h8",
        choose: "M8 2v8M5 7.500L8 10.500l3-3M2.500 10v2.500a1.500 1.500 0 001.500 1.500h8a1.500 1.500 0 " +
            "001.500-1.500V10",
        stack: "M2.500 7h11v6.500h-11zM4 4.500h8M5.500 2h5",
        spark: "M7 3l1.300 3.700L12 8 8.300 9.300 7 13 5.700 9.300 2 8l3.700-1.300zM12.500 2v3M11 3.500h3",
        side: "M2 3h12v10H2zM6 3v10"
    };

    function svg(tag, attrs) {
        var el = document.createElementNS("http://www.w3.org/2000/svg", tag);
        Object.keys(attrs || {}).forEach(function (key) {
            el.setAttribute(key, attrs[key]);
        });
        return el;
    }

    function icon(name, size) {
        var s = svg("svg", {width: size || 16, height: size || 16, viewBox: "0 0 16 16", "aria-hidden": "true"});
        if (name === "folder" || name === "gold") {
            var fill = name === "gold" ? "#e8b64c" : "#62c4ee";
            s.appendChild(svg("path", {d: "M1 3.500Q1 2.500 2 2.500h4l1.500 1.500H14q1 0 1 1V6H1z",
                fill: name === "gold" ? "#c8922a" : "#3da6d8"}));
            s.appendChild(svg("path", {d: "M1 5.500h14V12.500q0 1-1 1H2q-1 0-1-1z", fill: fill}));
        } else if (name === "file") {
            s.appendChild(svg("path", {d: "M3 1.500h7l3 3v10H3z", fill: "#fbfbfd", stroke: "#c4c4c9"}));
        } else if (name === "ready" || name === "error") {
            s.appendChild(svg("circle", {cx: 8, cy: 8, r: 7,
                fill: name === "ready" ? "var(--green)" : "var(--red)"}));
            s.appendChild(svg("path", {d: name === "ready" ? "M4.500 8.400l2.400 2.400 4.400-5.300" :
                "M5.500 5.500l5 5M10.500 5.500l-5 5", fill: "none", stroke: "#fff", "stroke-width": 1.8}));
        } else if (name === "review") {
            s.appendChild(svg("path", {d: "M8 1L15.200 14H.8z", fill: "var(--orange)"}));
            s.appendChild(svg("path", {d: "M8 5.500v4M8 11.500v.5", stroke: "#fff", "stroke-width": 1.7}));
        } else {
            s.appendChild(svg("path", {d: ICONS[name], fill: "none", stroke: "currentColor",
                "stroke-width": name === "check" || name === "dash" ? 2.4 : 1.4, "stroke-linecap": "round",
                "stroke-linejoin": "round"}));
        }
        return s;
    }

    /* h("div", {cls, text, onclick..., any attribute}, [children]) */
    function h(tag, props, kids) {
        var el = document.createElement(tag);
        if (tag === "button") {
            el.type = "button";
        }
        Object.keys(props || {}).forEach(function (key) {
            var value = props[key];
            if (value === null || value === undefined || value === false) {
                return;
            }
            if (key === "cls") {
                el.className = value;
            } else if (key === "text") {
                el.textContent = value;
            } else if (key === "value") {
                el.value = value;
            } else if (key.slice(0, 2) === "on") {
                el.addEventListener(key.slice(2), value);
            } else {
                el.setAttribute(key, value === true ? "" : value);
            }
        });
        (kids || []).forEach(function (kid) {
            if (kid || kid === 0) {
                el.appendChild(typeof kid === "object" ? kid : document.createTextNode(kid));
            }
        });
        return el;
    }

    function empty(el) {
        while (el.firstChild) {
            el.removeChild(el.firstChild);
        }
        return el;
    }

    function btn(label, onclick, props) {
        props = props || {};
        props.cls = "cn-btn " + (props.cls || "");
        props.onclick = onclick;
        return h("button", props, [label]);
    }

    function iconBtn(name, label, onclick, extra) {
        return btn(icon(name), onclick, {cls: "cn-icon " + (extra || ""), title: label, "aria-label": label});
    }

    /* `state`: true, false or "mixed". */
    function checkbox(state, label, onclick, disabled) {
        var el = h("button", {cls: "cn-cb", role: "checkbox", "aria-checked": String(state), "aria-label": label,
            disabled: disabled, onclick: function (e) {
                e.stopPropagation();
                onclick.call(this, e);
            }});
        if (state) {
            el.appendChild(icon(state === "mixed" ? "dash" : "check", 12));
        }
        return el;
    }

    function select(choices, value, label, onchange) {
        var el = h("select", {cls: "cn-select", "aria-label": label});
        fill(el, choices, value);
        if (onchange) {
            el.addEventListener("change", function () {
                onchange(el.value);
            });
        }
        var wrap = h("div", {cls: "cn-sel-wrap"}, [el, icon("down", 11)]);
        wrap.input = el;
        return wrap;
    }

    function fill(el, choices, value) {
        empty(el);
        (choices || []).forEach(function (choice) {
            el.appendChild(h("option", {value: choice[0], text: choice[1]}));
        });
        el.value = value === undefined ? "" : value;
    }

    /* A name elided in its middle: the end of a file name is what tells files apart. */
    function middle(text, cls) {
        text = String(text);
        var cut = text.length > 24 ? text.length - 12 : text.length;
        return h("span", {cls: "cn-mid " + (cls || "")}, [h("span", {text: text.slice(0, cut)}),
            h("span", {text: text.slice(cut)})]);
    }

    function plural(n, word) {
        return num(n) + " " + word + (n === 1 ? "" : "s");
    }

    function num(n) {
        return String(n || 0).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    }

    function two(n) {
        return (n < 10 ? "0" : "") + n;
    }

    function date(seconds) {
        if (!seconds) {
            return "";
        }
        var d = new Date(seconds * 1000);
        return two(d.getDate()) + "/" + two(d.getMonth() + 1) + "/" + d.getFullYear() + " " + two(d.getHours()) +
            ":" + two(d.getMinutes());
    }

    function duration(seconds) {
        seconds = Math.max(0, Math.round(seconds));
        var hours = Math.floor(seconds / 3600);
        return (hours ? hours + ":" + two(Math.floor(seconds / 60) % 60) : Math.floor(seconds / 60)) + ":" +
            two(seconds % 60);
    }

    function size(bytes) {
        var units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
        var i = 0;
        bytes = bytes || 0;
        while (bytes >= 1024 && i < units.length - 1) {
            bytes /= 1024;
            i++;
        }
        return (i ? bytes.toFixed(1) : bytes) + " " + units[i];
    }

    function baseName(path) {
        return String(path || "").replace(/^.*\//, "");
    }

    function inside(path, folder) {
        return path === folder || String(path).indexOf(folder + "/") === 0;
    }

    function isField(el) {
        return /^(INPUT|SELECT|TEXTAREA|BUTTON)$/.test(el.tagName);
    }

    /* Only the rows on screen are in the page: `render(i)` builds one. */
    function vlist(height, render, attrs) {
        var spacer = h("div");
        var el = h("div", attrs, [spacer]);
        var list = {el: el, count: 0};
        var queued = false;
        list.draw = function () {
            var first = Math.max(0, Math.floor(el.scrollTop / height) - 6);
            var last = Math.min(list.count, Math.ceil((el.scrollTop + (el.clientHeight || 800)) / height) + 6);
            var active = spacer.contains(document.activeElement) ? document.activeElement : null;
            list.drawing = true;
            empty(spacer);
            for (var i = first; i < last; i++) {
                var row = render(i);
                row.style.top = i * height + "px";
                row.setAttribute("data-i", i);
                spacer.appendChild(row);
            }
            if (active && spacer.contains(active)) {
                active.focus();
            }
            list.drawing = false;
        };
        list.set = function (count) {
            list.count = count;
            spacer.style.height = count * height + "px";
            list.draw();
        };
        list.reveal = function (i) {
            if (i * height < el.scrollTop) {
                el.scrollTop = i * height;
            } else if ((i + 1) * height > el.scrollTop + el.clientHeight) {
                el.scrollTop = (i + 1) * height - el.clientHeight;
            }
            list.draw();
        };
        list.rows = spacer.childNodes;
        el.addEventListener("scroll", function () {
            if (!queued) {
                queued = true;
                window.requestAnimationFrame(function () {
                    queued = false;
                    list.draw();
                });
            }
        });
        return list;
    }

    function rowIndex(e) {
        var row = e.target.closest("[data-i]");
        return row ? +row.getAttribute("data-i") : -1;
    }

    return {
        extend: "SYNO.SDS.AppWindow",

        constructor: function (cfg) {
            this.cnBox = new Ext.BoxComponent({autoEl: {tag: "div", cls: "cn-app"}});
            this.callParent([Ext.apply({
                title: "CleanName @VERSION@",  // filled by build_spk.py
                width: 1180,
                height: 760,
                minWidth: 860,
                minHeight: 520,
                resizable: true,
                maximizable: true,
                minimizable: true,
                layout: "fit",
                items: [this.cnBox]
            }, cfg)]);
            this.cnBox.on("afterrender", this.cnStart, this, {single: true});
            this.on("destroy", this.cnStop, this);
            if (this.cnBox.rendered) {
                this.cnStart();
            }
        },

        cnStart: function () {
            if (this.cnEls) {
                return;
            }
            var me = this;
            this.cnSheets = [];
            this.cnShortcuts = [];
            this.cnData = {rows: [], folders: []};
            this.cnActions = {tabs: []};
            this.cnPending = {files: 0, folders: 0};
            this.cnChoices = {};
            this.cnRev = null;
            this.cnWaiting = null;
            this.cnAfter = {};
            this.cnSel = "";  // selected shortcut, "" = all
            this.cnView = "files";
            this.cnFilter = {type: "all", status: "all", search: ""};
            this.cnSort = {key: "added", dir: -1};
            this.cnClosed = {};
            this.cnMarked = {};
            this.cnSig = {};
            if (!document.getElementById("cleanname-css")) {
                document.head.appendChild(h("style", {id: "cleanname-css", text: CSS}));
            }
            this.cnBuild();
            var resize = function () {
                if (!me.cnGone) {
                    me.cnResize();
                }
            };
            if (window.ResizeObserver) {
                this.cnObserver = new window.ResizeObserver(resize);
                this.cnObserver.observe(this.cnRoot);
            } else {
                this.on("resize", resize);
                this.on("bodyresize", resize);
            }
            this.cnResize();
            this.cnApi("settings", {}, function (data) {
                this.cnChoices = data.choices;
                this.cnFillFilters();
                this.cnShowContent();
            });
            this.cnPoll();
        },

        cnStop: function () {
            this.cnGone = true;
            clearTimeout(this.cnTimer);
            clearTimeout(this.cnWatchTimer);
            clearInterval(this.cnTick);
            this.cnCloseMenu();
            this.cnSheets = [];
            if (this.cnObserver) {
                this.cnObserver.disconnect();
            }
        },

        /* ---- server ---- */

        /* One request. `fail(error)` returning true means it dealt with the error itself. */
        cnApi: function (action, params, ok, fail) {
            var me = this;
            var token = "";
            var read = READS[action];
            try {
                token = _S("SynoToken") || "";
            } catch (e) {}
            var query = "?action=" + action;
            if (read) {
                Object.keys(params || {}).forEach(function (key) {
                    query += "&" + key + "=" + encodeURIComponent(params[key]);
                });
            }
            var xhr = new XMLHttpRequest();
            xhr.open(read ? "GET" : "POST", API + query, true);
            xhr.timeout = 120000;
            xhr.setRequestHeader("X-SYNO-TOKEN", token);
            if (!read) {
                xhr.setRequestHeader("Content-Type", "application/json");
            }
            xhr.onreadystatechange = function () {
                var answer;
                if (xhr.readyState !== 4 || me.cnGone || me.isDestroyed) {
                    return;
                }
                try {
                    answer = JSON.parse(xhr.responseText);
                } catch (e) {}
                if (answer && answer.success) {
                    if (ok) {
                        ok.call(me, answer.data);
                    }
                    return;
                }
                var error = (answer && answer.error) ||
                    {code: "http", message: "The CleanName service did not answer (HTTP " + xhr.status + ")."};
                if (error.code === "not_logged_in") {
                    me.cnLogout();
                    return;
                }
                if (fail && fail.call(me, error)) {
                    return;
                }
                if (error.code === "busy") {
                    me.cnAlert("CleanName is busy with another task. Try again when it has finished.");
                    me.cnPoll();
                } else {
                    me.cnAlert(error.message || error.code);
                }
            };
            xhr.send(read ? null : JSON.stringify(params || {}));
        },

        cnLogout: function () {
            clearTimeout(this.cnTimer);
            clearTimeout(this.cnWatchTimer);
            if (this.cnLoggedOut) {
                return;
            }
            this.cnLoggedOut = true;
            this.cnJobState = null;
            this.cnMessage = {text: "Your DSM session has ended. Sign in again.", bad: true};
            this.cnShowFooter();
            this.cnAlert("Your DSM session has ended. Sign in to DSM again, then reopen CleanName.");
        },

        cnPoll: function () {
            clearTimeout(this.cnTimer);
            if (this.cnGone || this.cnLoggedOut) {
                return;
            }
            if (this.cnPolling) {
                this.cnPollAgain = true; // the answer on its way may predate what we just did
                return;
            }
            this.cnPolling = true;
            var me = this;
            var done = function (delay) {
                me.cnPolling = false;
                clearTimeout(me.cnTimer);
                me.cnTimer = setTimeout(function () {
                    me.cnPoll();
                }, delay);
            };
            this.cnApi("status", {}, function (status) {
                if (this.cnPollAgain) {
                    this.cnPollAgain = false;
                    done(0);
                    return;
                }
                if (this.cnDown) {
                    this.cnDown = false;
                    this.cnMessage = null;
                }
                this.cnStatus(status);
                done(this.cnJobState ? 1000 : 10000);
            }, function (error) {
                this.cnDown = true;
                this.cnPollAgain = false;
                this.cnMessage = {text: "Cannot reach CleanName: " + (error.message || error.code) +
                    " Retrying…", bad: true};
                this.cnShowFooter();
                done(this.cnJobState ? 2000 : 10000);
                return true;
            });
        },

        cnStatus: function (status) {
            var job = status.job;
            var finished = null;
            if (this.cnStarting && !job) {
                return; // our write is not answered yet
            }
            if (job) {
                this.cnWaiting = job.id;
            } else if (this.cnWaiting !== null) {
                if (status.last && status.last.id === this.cnWaiting) {
                    finished = status.last;
                }
                this.cnWaiting = null;
            }
            this.cnShortcuts = status.shortcuts || [];
            this.cnLoaded = true;
            if (this.cnSel && !this.cnShortcut(this.cnSel)) {
                this.cnSel = "";
            }
            this.cnSetJob(job);
            if (finished) {
                this.cnMessage = {text: finished.message, bad: !finished.ok};
            }
            if (status.revision !== this.cnRev || status.pending.files !== this.cnPending.files ||
                    status.pending.folders !== this.cnPending.folders) {
                this.cnLoadItems();
            }
            this.cnRender();
            if (finished) {
                this.cnFinished(finished);
            }
        },

        cnSetJob: function (job) {
            var me = this;
            if (job && (!this.cnJobState || this.cnJobState.id !== job.id)) {
                this.cnSeen = Date.now() / 1000;
            }
            this.cnJobState = job || null;
            if (job && !this.cnTick) {
                this.cnTick = setInterval(function () {
                    me.cnShowProgress();
                }, 1000);
            } else if (!job && this.cnTick) {
                clearInterval(this.cnTick);
                this.cnTick = null;
            }
        },

        /* A job we asked for, or saw running, has ended. */
        cnFinished: function (last) {
            var after = this.cnAfter[last.id];
            delete this.cnAfter[last.id];
            if (this.cnView === "sizes") {
                this.cnLoadSizes();
            }
            if (after) {
                after.call(this, last);
            } else if (last.details && last.details.length) {
                this.cnSheet({title: "CleanName", width: 600, body: [
                    h("div", {cls: "cn-b cn-wrap", text: last.message}),
                    h("div", {cls: "cn-panel cn-wrap", style: "padding:10px", text: last.details.join("\n")})
                ], buttons: [{label: "Close"}]});
            } else if (!last.ok && !last.cancelled) {
                this.cnAlert(last.message);
            }
        },

        /* A write that may start a background job; `after(last)` runs when that job has ended. */
        cnJob: function (action, params, after, fail) {
            this.cnStarting = true;
            this.cnApi(action, params, function (data) {
                this.cnStarting = false;
                if (data && data.job !== null && data.job !== undefined) {
                    this.cnWaiting = data.job;
                    if (after) {
                        this.cnAfter[data.job] = after;
                    }
                    if (!this.cnJobState || this.cnJobState.id !== data.job) {
                        this.cnSetJob({id: data.job, kind: action, phase: "starting", done: 0, total: 0,
                            shortcut: (this.cnJobState || {}).shortcut});
                        this.cnRender();
                    }
                } else {
                    this.cnSetJob(null);
                    if (after) {
                        after.call(this, null);
                    }
                }
                this.cnPoll();
            }, function (error) {
                this.cnStarting = false;
                if (this.cnJobState && this.cnJobState.id === null) {
                    this.cnSetJob(null);
                    this.cnRender();
                }
                return fail ? fail.call(this, error) : false;
            });
        },

        /* ---- frame ---- */

        cnBuild: function () {
            var me = this;
            var els = this.cnEls = {};
            var root = this.cnRoot = this.cnBox.el.dom;
            empty(root);
            // nothing typed here may reach DSM's own shortcuts, or close the window
            ["keydown", "keypress", "keyup"].forEach(function (type) {
                root.addEventListener(type, function (e) {
                    e.stopPropagation();
                });
            });
            root.addEventListener("contextmenu", function (e) {
                if (e.target.tagName !== "INPUT") {
                    e.preventDefault();
                }
                e.stopPropagation();
            });

            els.gear = iconBtn("gear", "Menu", function () {
                me.cnGearMenu(this);
            });
            els.search = h("input", {cls: "cn-input", type: "text", placeholder: "Search", "aria-label": "Search",
                oninput: function () {
                    me.cnFilter.search = this.value;
                    me.cnShowContent();
                }});
            els.tools = h("div", {cls: "cn-row cn-tools"}, [els.gear,
                h("div", {cls: "cn-search"}, [icon("search", 15), els.search])]);

            els.shortcuts = h("div", {cls: "cn-short", role: "listbox", "aria-label": "Shortcuts"});
            els.add = btn(icon("plus"), function () {
                me.cnMenu(this, [["Add Shortcut…", function () {
                    me.cnAddFolder(false);
                }], ["Add Magic Folder…", function () {
                    me.cnAddFolder(true);
                }]]);
            }, {title: "Add a shortcut or a magic folder", "aria-label": "Add", style: "height:25px;padding:0 8px"});
            els.add.appendChild(icon("down", 11));
            els.remove = iconBtn("minus", "Remove the selected shortcut", function () {
                me.cnRemove(me.cnSel);
            });
            els.remove.style.cssText = "height:25px;width:26px";
            els.refreshAll = btn("Refresh", function () {
                me.cnRefresh([]);
            }, {title: "Read every shortcut again"});
            els.side = h("div", {cls: "cn-col cn-side"}, [els.tools,
                h("button", {cls: "cn-choose", onclick: function () {
                    me.cnAddFolder(false);
                }}, [icon("choose", 20), "Choose a Folder…"]),
                h("div", {cls: "cn-col cn-box"}, [
                    h("div", {cls: "cn-row", style: "padding:2px 0 0 4px"}, [
                        h("span", {cls: "cn-grow cn-b", text: "Shortcuts"}), els.add, els.remove]),
                    els.shortcuts, els.refreshAll])]);

            els.views = h("div", {cls: "cn-seg", role: "group", "aria-label": "View"},
                [["files", "Files"], ["folders", "Folders"], ["sizes", "Sizes"], ["actions", "Actions"]]
                    .map(function (view) {
                        return h("button", {"data-view": view[0], text: view[1], onclick: function () {
                            me.cnShowView(view[0]);
                        }});
                    }));
            els.type = select([["all", "All types"]], "all", "Filter by type", function (value) {
                me.cnFilter.type = value;
                me.cnShowContent();
            });
            els.status = select([["all", "All statuses"]], "all", "Filter by status", function (value) {
                me.cnFilter.status = value;
                me.cnShowContent();
            });
            els.type.className += " cn-filter";
            els.status.className += " cn-filter";
            els.collections = iconBtn("stack", "Group films by collection…", function () {
                me.cnTab = "collections";
                me.cnShowView("actions");
            }, "cn-extra");
            els.naming = btn("Aa", function () {
                me.cnSettings("Naming");
            }, {cls: "cn-icon cn-extra", title: "Naming format…", "aria-label": "Naming format"});
            els.clean = iconBtn("spark", "Clean…", function () {
                me.cnClean(me.cnSel);
            }, "cn-extra");
            els.refresh = btn("Refresh", function () {
                me.cnRefresh(me.cnSel ? [me.cnSel] : []);
            });
            els.apply = btn("Apply", function () {
                me.cnApply();
            }, {cls: "cn-primary", disabled: true});
            els.toggle = iconBtn("side", "Show Sidebar", function () {
                me.cnToggleSide();
            }, "cn-hidden");
            els.header = h("div", {cls: "cn-header"}, [els.toggle, els.views, els.type, els.status,
                h("div", {cls: "cn-spacer"}), els.collections, els.naming, els.clean, els.refresh, els.apply]);

            els.content = h("div", {cls: "cn-view"});
            els.footBar = h("div", {cls: "cn-bar cn-hidden"}, [h("i")]);
            els.footSpin = h("span", {cls: "cn-spin cn-hidden"});
            els.footText = h("span", {cls: "cn-grow cn-el", role: "status", "aria-live": "polite"});
            els.cancel = btn("Cancel", function () {
                me.cnCancelJob();
            }, {cls: "cn-hidden"});
            els.counts = h("div", {cls: "cn-counts cn-row", style: "gap:4px"});
            els.footer = h("div", {cls: "cn-footer"}, [els.footBar, els.footSpin, els.footText, els.cancel,
                els.counts]);
            els.main = h("div", {cls: "cn-col cn-main"}, [els.header, els.content, els.footer]);
            root.appendChild(els.side);
            root.appendChild(els.main);
            this.cnShowView("files");
        },

        cnResize: function () {
            var root = this.cnRoot;
            var width = root.clientWidth;
            if (!width) {
                return;
            }
            var narrow = width < 900;
            var shown = this.cnSide === undefined ? !narrow : this.cnSide;
            var main = width - (shown ? 264 : 0);
            var els = this.cnEls;
            els.side.classList.toggle("cn-hidden", !shown);
            els.toggle.classList.toggle("cn-hidden", shown);
            if (shown && els.tools.parentNode !== els.side) {
                els.side.insertBefore(els.tools, els.side.firstChild);
            } else if (!shown && els.tools.parentNode !== els.header) {
                els.header.insertBefore(els.tools, els.header.firstChild);
            }
            els.tools.style.flex = shown ? "none" : "0 1 150px";
            els.tools.lastChild.classList.toggle("cn-hidden", !shown && main < 1050);
            if (!shown && main < 1050) {
                els.tools.style.flex = "none";
            }
            root.classList.toggle("cn-mid-w", main < 885);
            root.classList.toggle("cn-small", main < 780);
            root.classList.toggle("cn-tiny", main < 620);
            if (this.cnList) {
                this.cnList.draw();
            }
            if (this.cnView === "sizes") {
                this.cnDrawSizes();
            }
        },

        cnToggleSide: function () {
            this.cnSide = this.cnEls.side.classList.contains("cn-hidden");
            this.cnResize();
        },

        cnGearMenu: function (anchor) {
            var me = this;
            this.cnMenu(anchor, [
                ["Settings…", function () {
                    me.cnSettings("Naming");
                }],
                ["Watched Folders…", function () {
                    me.cnWatch();
                }],
                ["Operation History…", function () {
                    me.cnHistory();
                }],
                null,
                ["Clean…", function () {
                    me.cnClean(me.cnSel);
                }],
                ["Empty Quarantine…", function () {
                    me.cnQuarantine();
                }],
                null,
                [this.cnEls.side.classList.contains("cn-hidden") ? "Show Sidebar" : "Hide Sidebar", function () {
                    me.cnToggleSide();
                }]
            ]);
        },

        cnShortcut: function (path) {
            return this.cnShortcuts.filter(function (s) {
                return s.path === path;
            })[0];
        },

        cnSelect: function (path) {
            this.cnSel = path;
            this.cnZoom = null;
            this.cnMarked = {};
            this.cnRender();
            this.cnShowContent();
            if (this.cnView === "sizes") {
                this.cnLoadSizes();
            }
        },

        cnRender: function () {
            this.cnShowSidebar();
            this.cnShowHeader();
            this.cnShowFooter();
            this.cnShowProgress();
            // the content is only rebuilt when what it stands for changes: scroll and focus survive the polls
            var sig = JSON.stringify([this.cnLoading(), this.cnLoaded, this.cnShortcuts.length,
                (this.cnShortcut(this.cnSel) || {}).available, !!this.cnJobState]);
            if (sig !== this.cnSig.content) {
                this.cnSig.content = sig;
                this.cnShowContent();
            }
        },

        cnShowSidebar: function () {
            var me = this;
            var els = this.cnEls;
            var job = this.cnJobState;
            var list = this.cnShortcuts.slice();
            var reading = job ? job.shortcut : "";
            els.remove.disabled = !this.cnSel || !!job;
            els.refreshAll.disabled = !!job || !list.length;
            var sig = JSON.stringify([list, this.cnSel, reading]);
            if (sig === this.cnSig.side) {
                return;
            }
            this.cnSig.side = sig;
            var focused = els.shortcuts.contains(document.activeElement);
            empty(els.shortcuts);
            var total = list.reduce(function (n, s) {
                return n + (s.count || 0);
            }, 0);
            var all = {path: "", name: "All shortcuts", count: total, available: true,
                scanned: list.length && list.every(function (s) {
                    return s.scanned;
                })};
            [all].concat(list).forEach(function (s) {
                var mark = s.path && s.path === reading ? h("span", {cls: "cn-spin", "aria-label": "Reading"}) :
                    s.count ? h("span", {cls: "cn-pill", text: num(s.count)}) :
                        s.scanned && s.available ? h("span", {cls: "cn-ok", title: "Nothing to rename"},
                            [icon("check", 13)]) : null;
                var item = h("button", {cls: "cn-item" + (s.available ? "" : " cn-off"), role: "option",
                    "aria-selected": String(me.cnSel === s.path), "data-path": s.path,
                    title: s.path + (s.magic ? "\nMagic folder" : "") + (s.available ? "" : "\nUnavailable"),
                    onclick: function () {
                        me.cnSelect(s.path);
                    },
                    oncontextmenu: function (e) {
                        e.preventDefault();
                        if (!s.path) {
                            return;
                        }
                        var busy = !!me.cnJobState;
                        me.cnMenu(e, [["Refresh", function () {
                            me.cnRefresh([s.path]);
                        }, busy], ["Clean…", function () {
                            me.cnClean(s.path);
                        }, busy], ["Remove", function () {
                            me.cnRemove(s.path);
                        }, busy]]);
                    }}, [icon(s.magic ? "gold" : "folder", 17), h("span", {cls: "cn-grow cn-el", text: s.name}),
                    mark]);
                els.shortcuts.appendChild(item);
                if (focused && me.cnSel === s.path) {
                    item.focus();
                }
            });
        },

        cnShowHeader: function () {
            var els = this.cnEls;
            var job = this.cnJobState;
            var view = this.cnView;
            var count = this.cnPending.files + this.cnPending.folders;
            Array.prototype.forEach.call(els.views.childNodes, function (b) {
                b.setAttribute("aria-pressed", String(b.getAttribute("data-view") === view));
            });
            els.type.input.disabled = view !== "files";
            els.status.input.disabled = view !== "files";
            els.status.input.value = this.cnFilter.status;
            els.refresh.disabled = !!job || !this.cnShortcuts.length;
            els.clean.disabled = !!job || !this.cnShortcuts.length;
            els.apply.textContent = job ? (PHASES[job.phase] && PHASES[job.phase][2] >= 0 ? "Checking…" :
                "Working…") : !count ? "Apply" : "Apply " + plural(count, "change");
            els.apply.disabled = !!job || !count;
        },

        cnFillFilters: function () {
            var els = this.cnEls;
            if (this.cnChoices.type_filter) {
                fill(els.type.input, this.cnChoices.type_filter, this.cnFilter.type);
            }
            if (this.cnChoices.status_filter) {
                fill(els.status.input, this.cnChoices.status_filter, this.cnFilter.status);
            }
        },

        cnSetStatusFilter: function (key) {
            this.cnFilter.status = key;
            this.cnShowView("files");
        },

        /* ---- progress ---- */

        /* True when the central area must show the loader: a reading job and nothing to show yet. */
        cnLoading: function () {
            var job = this.cnJobState;
            var sel = this.cnSel;
            return !!job && (this.cnView === "files" || this.cnView === "folders") &&
                (PHASES[job.phase] || [0, 0, -1])[2] >= 0 && !this.cnData.rows.some(function (row) {
                    return !sel || row.origin === sel;
                });
        },

        cnJobFacts: function () {
            var job = this.cnJobState;
            var now = Date.now() / 1000;
            var phase = PHASES[job.phase] || [job.phase + "…", job.phase, -1];
            var since = function (at, fallback) {
                return at && now >= at ? now - at : now - fallback;
            };
            var elapsed = since(job.started_at, this.cnSeen);
            var inPhase = since(job.phase_started_at, this.cnSeen);
            var left = "";
            if (job.phase === "analyzing" && job.total && job.done > job.total * 0.05 && inPhase > 3) {
                left = duration(inPhase * (job.total - job.done) / job.done);
            }
            return {title: phase[0], verb: phase[1], step: phase[2], elapsed: duration(elapsed), left: left,
                ratio: job.total ? Math.min(1, job.done / job.total) : null};
        },

        cnShowProgress: function () {
            var job = this.cnJobState;
            if (!job) {
                return;
            }
            var facts = this.cnJobFacts();
            var setBar = function (bar) {
                bar.classList.toggle("cn-ind", facts.ratio === null);
                bar.firstChild.style.width = facts.ratio === null ? "" : facts.ratio * 100 + "%";
                if (facts.ratio === null) {
                    bar.removeAttribute("aria-valuenow");
                } else {
                    bar.setAttribute("aria-valuenow", Math.round(facts.ratio * 100));
                }
            };
            var card = this.cnCard;
            if (card && card.el.parentNode) {
                var shortcut = this.cnShortcut(job.shortcut || this.cnSel);
                card.title.textContent = job.cancelling ? "Cancelling…" : facts.title;
                card.where.textContent = (shortcut ? shortcut.name : baseName(job.shortcut) || "All shortcuts") +
                    (job.shortcut_count > 1 ? " · " + job.shortcut_index + " of " + job.shortcut_count : "");
                setBar(card.bar);
                card.count.textContent = job.total ? num(job.done) + " of " + num(job.total) : " ";
                card.folders.textContent = num(job.folders);
                card.files.textContent = num(job.files);
                card.found.textContent = num(job.found);
                card.elapsed.textContent = facts.elapsed;
                card.left.textContent = facts.left || "–";
                card.current.textContent = job.current || " ";
                card.cancel.disabled = !!job.cancelling || job.id === null;
                Array.prototype.forEach.call(card.steps.childNodes, function (li, i) {
                    li.className = i === facts.step ? "cn-now" : i < facts.step ? "cn-done" : "";
                });
            }
            var els = this.cnEls;
            setBar(els.footBar);
            if (!this.cnDown) {
                els.footText.textContent = this.cnLoading() ? "" : (job.cancelling ? "Cancelling… " : "") +
                    facts.verb + (job.total ? " " + num(job.done) + " of " + num(job.total) : "…") +
                    (job.current ? " – " + job.current : "");
                els.footText.title = job.current || "";
            }
            if (this.cnSheetProgress) {
                this.cnSheetProgress.textContent = facts.verb + (job.total ? " " + num(job.done) + " of " +
                    num(job.total) : "…") + (job.current ? " – " + job.current : "");
            }
        },

        cnShowFooter: function () {
            var els = this.cnEls;
            var job = this.cnJobState;
            var card = !job || this.cnLoading();
            els.footBar.classList.toggle("cn-hidden", !!card);
            els.footSpin.classList.toggle("cn-hidden", !!card);
            els.cancel.classList.toggle("cn-hidden", !!card);
            els.cancel.disabled = !!job && (!!job.cancelling || job.id === null);
            if (!job || this.cnDown) {
                var message = this.cnMessage || {text: ""};
                els.footText.textContent = message.text;
                els.footText.title = message.text;
                els.footText.className = "cn-grow cn-el" + (message.bad ? " cn-bad" : "");
            } else {
                els.footText.className = "cn-grow cn-el";
            }
            this.cnShowCounts();
        },

        cnShowCounts: function () {
            var me = this;
            var sel = this.cnSel;
            var c = {total: 0, ready: 0, review: 0, error: 0, unchanged: 0, excluded: 0, ignored: 0};
            this.cnData.rows.forEach(function (row) {
                if (!row.folder && (!sel || row.origin === sel)) {
                    c.total++;
                    var key = row.ignored ? "ignored" : RED[row.status] ? "error" : row.status;
                    c[key] = (c[key] || 0) + 1;
                }
            });
            var sig = JSON.stringify(c);
            if (sig === this.cnSig.counts) {
                return;
            }
            this.cnSig.counts = sig;
            var box = empty(this.cnEls.counts);
            if (!c.total) {
                return;
            }
            box.appendChild(h("span", {text: plural(c.total, "item")}));
            [["ready", "ready", "ready"], ["review", "need review", "review"], ["error", "errors", "problems"],
                ["unchanged", "unchanged", "unchanged"], ["excluded", "excluded", "excluded"],
                ["ignored", "ignored", "ignored"]].forEach(function (part) {
                if (c[part[0]]) {
                    box.appendChild(h("span", {text: "·"}));
                    box.appendChild(h("button", {text: num(c[part[0]]) + " " + part[1], onclick: function () {
                        me.cnSetStatusFilter(part[2]);
                    }}));
                }
            });
        },

        cnCancelJob: function () {
            if (this.cnJobState) {
                this.cnJobState.cancelling = true;
                this.cnShowProgress();
                this.cnShowFooter();
                this.cnApi("cancel", {}, this.cnPoll);
            }
        },

        cnBuildCard: function () {
            var me = this;
            var card = this.cnCard = {
                title: h("h2"),
                where: h("div", {cls: "cn-dim cn-el"}),
                steps: h("ol", {cls: "cn-steps"}, STEPS.map(function (step) {
                    return h("li", {text: step});
                })),
                bar: h("div", {cls: "cn-bar", role: "progressbar", "aria-label": "Progress"}, [h("i")]),
                count: h("div", {cls: "cn-note"}),
                current: h("div", {cls: "cn-note cn-el"}),
                cancel: btn("Cancel", function () {
                    me.cnCancelJob();
                })
            };
            var figures = [["folders", "Folders read"], ["files", "Files read"], ["found", "Media found"],
                ["elapsed", "Elapsed"], ["left", "Time left"]].map(function (figure) {
                card[figure[0]] = h("b");
                return h("div", {}, [card[figure[0]], h("span", {text: figure[1]})]);
            });
            card.el = h("div", {cls: "cn-card", role: "group", "aria-label": "Reading progress"}, [
                h("div", {}, [card.title, card.where]), card.steps, card.bar, card.count,
                h("div", {cls: "cn-figs"}, figures), card.current,
                h("div", {cls: "cn-row"}, [h("span", {cls: "cn-grow cn-note",
                    text: "The first reading of a folder is the longest. The next ones reuse it."}), card.cancel])]);
            return card.el;
        },

        /* ---- views ---- */

        cnShowView: function (view) {
            this.cnView = view;
            this.cnSig.content = null;
            this.cnShowHeader();
            this.cnShowContent();
            this.cnShowFooter();
            this.cnShowProgress();
            if (view === "sizes") {
                this.cnLoadSizes();
            }
        },

        cnShowContent: function () {
            var content = this.cnEls.content;
            var old = this.cnList;
            var top = old && this.cnListView === this.cnView ? old.el.scrollTop : 0;
            var focused = old && old.el.contains(document.activeElement);
            this.cnList = null;
            this.cnRendering = true;
            empty(content);
            this.cnRendering = false;
            this.cnListView = this.cnView;
            if (this.cnView === "sizes") {
                this.cnShowSizes();
            } else if (this.cnView === "actions") {
                this.cnShowActions();
            } else {
                this.cnShowTree();
            }
            if (this.cnList) {
                this.cnList.el.scrollTop = top;
                this.cnList.draw();
                if (focused) {
                    (this.cnEditing && this.cnList.el.contains(this.cnEditing.input) ? this.cnEditing.input :
                        this.cnList.el).focus();
                }
            }
        },

        cnMessageView: function (text, button) {
            this.cnEls.content.appendChild(h("div", {cls: "cn-empty"}, [h("div", {text: text}), button]));
        },

        /* One request at a time: a long list must be able to arrive while status keeps being polled. */
        cnLoadItems: function () {
            if (this.cnItemsBusy) {
                this.cnItemsAgain = true;
                return;
            }
            this.cnItemsBusy = true;
            var done = function () {
                this.cnItemsBusy = false;
                if (this.cnItemsAgain) {
                    this.cnItemsAgain = false;
                    this.cnLoadItems();
                }
            };
            this.cnApi("items", {}, function (data) {
                [data.rows, data.folders].forEach(function (rows) {  // the service leaves the default values out
                    rows.forEach(function (row) {
                        Object.keys(ROW_DEFAULTS).forEach(function (key) {
                            if (row[key] === undefined) {
                                row[key] = ROW_DEFAULTS[key];
                            }
                        });
                    });
                });
                this.cnRev = data.revision;
                this.cnPending = data.pending;
                this.cnData = data;
                this.cnShowHeader();
                this.cnShowFooter();
                if (this.cnView === "files" || this.cnView === "folders") {
                    this.cnShowContent();
                    this.cnShowProgress();
                }
                this.cnLoadActions();
                done.call(this);
            }, function (error) {
                this.cnItemsAgain = false;
                done.call(this);
                this.cnRev = null;
                this.cnMessage = {text: "Cannot load the list: " + (error.message || error.code), bad: true};
                this.cnShowFooter();
                return true;
            });
        },

        cnLoadActions: function () {
            this.cnApi("actions", {}, function (data) {
                this.cnActions = data;
                if (this.cnView !== "sizes") {
                    this.cnShowContent();
                    this.cnShowProgress();
                }
            }, function () {
                return true; // the banner just stays as it was; the next change asks again
            });
        },

        /* The rows of the Files view after filters and sort; folders stay with their children. */
        cnVisible: function () {
            var sel = this.cnSel;
            var filter = this.cnFilter;
            var needle = filter.search.toLowerCase();
            var sort = this.cnSort;
            var closed = this.cnClosed;
            var roots = [];
            var stack = [];
            this.cnData.rows.forEach(function (row, index) {
                var node = {row: row, index: index, kids: []};
                stack.length = Math.min(stack.length, row.depth);
                (stack.length ? stack[stack.length - 1].kids : roots).push(node);
                stack.push(node);
            });
            var narrowed = filter.type !== "all" || filter.status !== "all";
            var matches = function (row) {
                if (sel && row.origin !== sel) {
                    return false;
                }
                if (row.folder && narrowed) {
                    return false;
                }
                if (filter.type !== "all" && (row.types || []).indexOf(filter.type) < 0) {
                    return false;
                }
                if (filter.status === "ignored") {
                    return row.ignored;
                }
                return filter.status === "all" || !!(STATUS_SETS[filter.status] || {})[row.status];
            };
            var prune = function (nodes, found) {
                return nodes.filter(function (node) {
                    var hit = found || !needle || (node.row.name + "\n" + node.row.new_name).toLowerCase()
                        .indexOf(needle) >= 0;
                    node.kids = prune(node.kids, needle && hit);
                    return node.kids.length > 0 || (hit && matches(node.row));
                });
            };
            var key = function (node) {
                return sort.key === "name" ? node.row.name.toLowerCase() : node.row.added || 0;
            };
            var out = [];
            var walk = function (nodes, parent) {
                nodes.sort(function (a, b) {
                    var x = key(a);
                    var y = key(b);
                    return x < y ? -sort.dir : x > y ? sort.dir : a.index - b.index;
                });
                nodes.forEach(function (node) {
                    var at = out.length;
                    out.push({row: node.row, depth: node.row.depth, parent: parent, kids: node.kids.length > 0});
                    if (node.kids.length && !closed[node.row.id]) {
                        walk(node.kids, at);
                    } else if (node.kids.length) {
                        out[at].hidden = node.kids;
                    }
                });
            };
            walk(prune(roots), -1);
            return out;
        },

        cnShowTree: function () {
            var me = this;
            var content = this.cnEls.content;
            var files = this.cnView === "files";
            var sel = this.cnSel;
            if (this.cnLoading()) {
                content.appendChild(h("div", {cls: "cn-empty"}, [this.cnBuildCard()]));
                return;
            }
            var needle = this.cnFilter.search.toLowerCase();
            this.cnTreeRows = files ? this.cnVisible() : this.cnData.folders.filter(function (row) {
                return (!sel || row.origin === sel) && (!needle ||
                    (row.name + "\n" + row.new_name).toLowerCase().indexOf(needle) >= 0);
            }).map(function (row) {
                return {row: row, depth: 0, parent: -1};
            });
            if (files) {
                this.cnBanners(content);
            }
            if (!this.cnTreeRows.length) {
                var shortcut = this.cnShortcut(sel);
                if (!this.cnLoaded) {
                    this.cnMessageView("Loading…", h("span", {cls: "cn-spin"}));
                } else if (!this.cnShortcuts.length) {
                    this.cnMessageView("Choose a folder to see what CleanName would rename.",
                        btn("Choose a Folder…", function () {
                            me.cnAddFolder(false);
                        }, {cls: "cn-primary"}));
                } else if (shortcut && !shortcut.available) {
                    this.cnMessageView("This folder is unavailable. Is its volume mounted and readable?");
                } else {
                    this.cnMessageView(this.cnData.rows.length || this.cnData.folders.length ?
                        "Nothing to show here." : "No media files in this folder.");
                }
                return;
            }
            var checkable = this.cnTreeRows.filter(function (entry) {
                return entry.row.checkable;
            });
            var on = checkable.filter(function (entry) {
                return entry.row.checked;
            }).length;
            var all = checkable.length > 0 && on === checkable.length;
            var master = checkbox(all ? true : on ? "mixed" : false, "Check all visible rows", function () {
                me.cnCheck(checkable.map(function (entry) {
                    return entry.row.id;
                }), !all);
            }, !checkable.length || !!this.cnJobState);
            var head = function (key, label, cls) {
                if (!files || !key) {
                    return h("div", {cls: cls, text: label});
                }
                return h("div", {cls: cls}, [h("button", {title: "Sort by " + label.toLowerCase(), onclick: function () {
                    me.cnSort = {key: key, dir: me.cnSort.key === key ? -me.cnSort.dir : key === "name" ? 1 : -1};
                    me.cnShowContent();
                }}, [label, me.cnSort.key === key ? icon("down", 11) : null])]);
            };
            var first = head("name", "Original name", "cn-c1");
            first.insertBefore(master, first.firstChild);
            content.appendChild(h("div", {cls: "cn-cols"}, [first, head("", "Transformed name", "cn-c2"),
                files ? head("", "Content type", "cn-c3") : null,
                files ? head("added", "Date Added", "cn-c4") : null]));
            var list = this.cnList = vlist(ROW, function (i) {
                return me.cnTreeRow(i);
            }, {cls: "cn-list", role: "treegrid", tabindex: "0", "aria-label": files ? "Files" : "Folders",
                "aria-multiselectable": "true"});
            list.el.addEventListener("mousedown", function (e) {
                var i = rowIndex(e);
                if (i >= 0 && !isField(e.target) && !e.target.closest(".cn-twist")) {
                    if (e.button === 0 || !me.cnMarked[me.cnTreeRows[i].row.id]) {
                        me.cnMark(i, e.shiftKey, e.metaKey || e.ctrlKey);
                    }
                }
            });
            list.el.addEventListener("dblclick", function (e) {
                var i = rowIndex(e);
                if (i >= 0 && !isField(e.target) && e.target.closest(".cn-c2")) {
                    me.cnEditName(i);
                }
            });
            list.el.addEventListener("contextmenu", function (e) {
                if (rowIndex(e) >= 0) {
                    me.cnRowMenu(e, rowIndex(e));
                }
            });
            list.el.addEventListener("keydown", function (e) {
                me.cnKey(e);
            });
            content.appendChild(list.el);
            list.set(this.cnTreeRows.length);
        },

        cnTreeRow: function (i) {
            var me = this;
            var entry = this.cnTreeRows[i];
            var row = entry.row;
            var files = this.cnView === "files";
            var dir = !files || row.folder || row.is_dir;
            var muted = row.ignored || (MUTED[row.status] && !row.folder) ? " cn-muted" : "";
            var tip = [row.folder_path ? row.folder_path + "/" + row.name : row.name];
            if (row.new_name) {
                tip.push("→ " + row.new_name);
            }
            (row.problems || []).forEach(function (problem) {
                tip.push(problem.cause + (problem.solution ? " — " + problem.solution : ""));
            });
            if (row.message && !(row.problems || []).length) {
                tip.push(row.message);
            }
            var twist = null;
            if (files) {
                twist = h("span", {cls: "cn-twist", style: "margin-left:" + entry.depth * 18 + "px"},
                    entry.kids ? [icon(this.cnClosed[row.id] ? "right" : "down", 14)] : []);
                if (entry.kids) {
                    twist.addEventListener("click", function () {
                        me.cnFold(row.id);
                    });
                }
            }
            var check = row.checkable ? checkbox(!!row.checked, "Check " + row.name, function () {
                me.cnCheck([row.id], !row.checked);
            }, !!this.cnJobState) : null;
            var name = h("div", {cls: "cn-c1" + muted + (dir ? " cn-b" : "")}, [twist, check,
                icon(dir ? "folder" : "file", 16), middle(row.name, "cn-grow"),
                row.count ? h("span", {cls: "cn-pill cn-pale", text: num(row.count)}) : null]);
            var state = !muted && (!files || !dir) ? (RED[row.status] ? "error" :
                row.status === "ready" || row.status === "review" ? row.status : null) : null;
            var target;
            if (this.cnEditing && this.cnEditing.id === row.id) {
                target = this.cnEditing.input;
            } else {
                target = middle(row.new_name || row.name, "cn-grow");
            }
            var second = h("div", {cls: "cn-c2" + muted + (dir ? " cn-b" : "")}, [
                state ? h("span", {"aria-label": row.status_label, role: "img"}, [icon(state, 15)]) : null, target]);
            var third = null;
            var fourth = null;
            if (files) {
                third = h("div", {cls: "cn-c3 cn-el" + muted});
                if (row.can_type && !row.folder) {
                    var choices = (this.cnChoices.content_type || []).slice();
                    if (!choices.some(function (choice) {
                        return choice[0] === row.type;
                    })) {
                        choices.unshift([row.type, row.type_label || "Automatic"]);
                    }
                    var picker = select(choices, row.type, "Content type of " + row.name, function (value) {
                        me.cnJob("edit", {ids: [row.id], type: value || null});
                    });
                    picker.input.disabled = !!this.cnJobState;
                    third.appendChild(picker);
                } else {
                    third.textContent = row.folder ? "" : row.type_label || "";
                }
                fourth = h("div", {cls: "cn-c4" + muted, text: date(row.added)});
            }
            return h("div", {cls: "cn-tr" + (i % 2 ? " cn-alt" : "") + (entry.depth === 0 && i && files ?
                " cn-group" : "") + (this.cnMarked[row.id] ? " cn-sel" : ""), role: "row", "data-id": row.id,
                id: this.id + "-r" + i, title: tip.join("\n"), "aria-level": entry.depth + 1,
                "aria-selected": String(!!this.cnMarked[row.id]),
                "aria-expanded": entry.kids ? String(!this.cnClosed[row.id]) : null},
                [name, second, third, fourth]);
        },

        cnFold: function (id) {
            this.cnClosed[id] = !this.cnClosed[id];
            this.cnShowContent();
        },

        /* Selection changes only repaint classes, so a double click still lands on the same element. */
        cnMark: function (i, range, toggle) {
            var rows = this.cnTreeRows;
            var id = rows[i].row.id;
            if (range && this.cnAnchor < rows.length) {
                this.cnMarked = {};
                for (var j = Math.min(i, this.cnAnchor); j <= Math.max(i, this.cnAnchor); j++) {
                    this.cnMarked[rows[j].row.id] = true;
                }
            } else {
                if (!toggle) {
                    this.cnMarked = {};
                }
                if (toggle && this.cnMarked[id]) {
                    delete this.cnMarked[id];
                } else {
                    this.cnMarked[id] = true;
                }
                this.cnAnchor = i;
            }
            this.cnCursor = i;
            var marked = this.cnMarked;
            Array.prototype.forEach.call(this.cnList.rows, function (row) {
                var on = !!marked[row.getAttribute("data-id")];
                row.classList.toggle("cn-sel", on);
                row.setAttribute("aria-selected", String(on));
            });
            this.cnList.el.setAttribute("aria-activedescendant", this.id + "-r" + i);
        },

        cnMarkedRows: function () {
            var marked = this.cnMarked;
            return this.cnTreeRows.map(function (entry) {
                return entry.row;
            }).filter(function (row) {
                return marked[row.id];
            });
        },

        cnKey: function (e) {
            if (isField(e.target)) {
                return;
            }
            var rows = this.cnTreeRows;
            var i = this.cnCursor >= 0 && this.cnCursor < rows.length ? this.cnCursor : 0;
            var entry = rows[i];
            var next = null;
            var key = e.key;
            if (key === "ArrowDown") {
                next = this.cnMarked[entry.row.id] ? i + 1 : i;
            } else if (key === "ArrowUp") {
                next = i - 1;
            } else if (key === "Home") {
                next = 0;
            } else if (key === "End") {
                next = rows.length - 1;
            } else if (key === "ArrowLeft") {
                if (entry.kids && !this.cnClosed[entry.row.id]) {
                    this.cnFold(entry.row.id);
                } else if (entry.parent >= 0) {
                    next = entry.parent;
                }
            } else if (key === "ArrowRight") {
                if (entry.kids && this.cnClosed[entry.row.id]) {
                    this.cnFold(entry.row.id);
                } else if (entry.kids) {
                    next = i + 1;
                }
            } else if (key === " ") {
                var checkable = this.cnMarkedRows().filter(function (row) {
                    return row.checkable;
                });
                this.cnCheck(checkable.map(function (row) {
                    return row.id;
                }), !checkable.every(function (row) {
                    return row.checked;
                }));
            } else if (key === "Enter" || key === "F2") {
                this.cnEditName(i);
            } else if (key === "a" && (e.metaKey || e.ctrlKey)) {
                var marked = this.cnMarked;
                rows.forEach(function (other) {
                    marked[other.row.id] = true;
                });
                this.cnList.draw();
            } else {
                return;
            }
            e.preventDefault();
            if (next !== null && next >= 0 && next < rows.length) {
                this.cnList.reveal(next);
                this.cnMark(next, e.shiftKey, false);
            }
        },

        cnRowMenu: function (e, i) {
            var me = this;
            var row = this.cnTreeRows[i].row;
            var rows = this.cnMarkedRows();
            var ids = rows.map(function (r) {
                return r.id;
            });
            var checkable = rows.filter(function (r) {
                return r.checkable;
            }).map(function (r) {
                return r.id;
            });
            var busy = !!this.cnJobState;
            var items = [["Check", function () {
                me.cnCheck(checkable, true);
            }, busy || !checkable.length], ["Uncheck", function () {
                me.cnCheck(checkable, false);
            }, busy || !checkable.length]];
            if (this.cnView === "files") {
                var one = rows.length === 1 && row.can_rename && !busy;
                var ignored = rows.every(function (r) {
                    return r.ignored;
                });
                items.push(null, ["Edit Name…", function () {
                    me.cnEditName(i);
                }, !one], ["Automatic Name", function () {
                    me.cnJob("edit", {ids: [row.id], name: null});
                }, !one], [ignored ? "Stop Ignoring" : "Ignore", function () {
                    me.cnJob("ignore", {ids: ids, value: !ignored});
                }, busy]);
            }
            this.cnMenu(e, items);
        },

        cnEditName: function (i) {
            var me = this;
            var row = this.cnTreeRows[i].row;
            if (this.cnView !== "files" || !row.can_rename || this.cnJobState) {
                return;
            }
            var initial = baseName(row.new_name || row.name);
            var finish = function (commit) {
                if (!me.cnEditing || me.cnRendering || me.cnList.drawing) {
                    return;
                }
                var value = me.cnEditing.input.value;
                me.cnEditing = null;
                me.cnList.draw();
                if (commit && value !== initial) {
                    me.cnJob("edit", {ids: [row.id], name: value.trim() || null});
                }
            };
            var input = h("input", {cls: "cn-input cn-grow", type: "text", value: initial,
                "aria-label": "New name of " + row.name, onkeydown: function (e) {
                    e.stopPropagation();
                    if (e.key === "Enter" || e.key === "Escape") {
                        e.preventDefault();
                        finish(e.key === "Enter");
                        me.cnList.el.focus();
                    }
                }, onblur: function () {
                    finish(true);
                }});
            this.cnEditing = {id: row.id, input: input};
            this.cnList.draw();
            input.focus();
            var dot = initial.lastIndexOf(".");
            input.setSelectionRange(0, dot > 0 ? dot : initial.length);
        },

        /* Only the check marks change: the list is not reloaded, so nothing moves. */
        cnCheck: function (ids, value) {
            if (!ids.length || this.cnJobState) {
                return;
            }
            var mark = function (checked) {
                [this.cnData.rows, this.cnData.folders].forEach(function (rows) {
                    rows.forEach(function (row) {
                        if (row.checkable && checked[row.id] !== undefined) {
                            row.checked = checked[row.id];
                        }
                    });
                });
                this.cnShowContent();
            };
            var asked = {};
            ids.forEach(function (id) {
                asked[id] = value;
            });
            mark.call(this, asked);  // at once: a NAS takes a moment to answer
            this.cnApi("check", {ids: ids, value: value}, function (data) {
                if (data.revision !== this.cnRev + 1) {  // another window changed the list meanwhile
                    this.cnLoadItems();
                    return;
                }
                this.cnRev = data.revision;
                if (this.cnActions) {
                    this.cnActions.revision = data.revision;  // a check changes no action
                }
                this.cnPending = data.pending;
                this.cnShowHeader();
                mark.call(this, data.checked);
            }, function () {
                this.cnLoadItems();
                return false;
            });
        },

        cnApply: function () {
            var params = {revision: this.cnRev, pending: {files: this.cnPending.files,
                folders: this.cnPending.folders}};
            var what = [];
            if (params.pending.files) {
                what.push(plural(params.pending.files, "file"));
            }
            if (params.pending.folders) {
                what.push(plural(params.pending.folders, "folder"));
            }
            this.cnConfirm("Rename and organise " + what.join(" and ") + "? You can undo this from the history.",
                "Apply", function () {
                    this.cnJob("apply", params, null, function (error) {
                        if (error.code !== "stale") {
                            return false;
                        }
                        this.cnAlert("The list changed since it was shown. It has been reloaded: " +
                            "check it, then apply again.");
                        this.cnLoadItems();
                        return true;
                    });
                });
        },

        /* ---- shortcuts ---- */

        cnAddFolder: function (magic) {
            this.cnChooseFolder(magic ? "Add Magic Folder" : "Add Shortcut", "", function (path) {
                if (this.cnShortcut(path) && (!magic || this.cnShortcut(path).magic)) {
                    this.cnSelect(path);
                    return;
                }
                if (this.cnJobState) {
                    this.cnAlert("CleanName is busy with another task. Try again when it has finished.");
                    return;
                }
                // shown at once: the first answer of the service may take a while
                if (!this.cnShortcut(path)) {
                    this.cnShortcuts = this.cnShortcuts.concat([{path: path, name: baseName(path), count: 0,
                        available: true, magic: magic}]);
                }
                this.cnSetJob({id: null, kind: "shortcut_add", phase: "starting", done: 0, total: 0,
                    shortcut: path});
                this.cnStarting = true;
                if (this.cnView === "sizes" || this.cnView === "actions") {
                    this.cnView = "files";
                }
                this.cnSelect(path);
                this.cnShowView(this.cnView);
                this.cnJob("shortcut_add", {path: path, magic: magic});
            });
        },

        cnRemove: function (path) {
            var shortcut = this.cnShortcut(path);
            if (!shortcut || this.cnJobState) {
                return;
            }
            this.cnConfirm("Remove “" + shortcut.name + "” from the shortcuts? No file is touched." +
                (shortcut.magic ? " The folder will no longer be watched." : ""), "Remove", function () {
                this.cnApi("shortcut_remove", {path: path}, function () {
                    this.cnSel = "";
                    this.cnPoll();
                });
            });
        },

        cnRefresh: function (paths) {
            if (!this.cnJobState) {
                this.cnJob("refresh", {paths: paths});
            }
        },

        /* ---- Actions view and banners ---- */

        /* The actions of the selected shortcut, per tab. */
        cnTabList: function () {
            var sel = this.cnSel;
            return (this.cnActions.tabs || []).map(function (tab) {
                return {key: tab.key, title: tab.title, explanation: tab.explanation,
                    actions: tab.actions.filter(function (a) {
                        return !sel || a.origin === sel;
                    })};
            });
        },

        cnBanners: function (content) {
            var me = this;
            var sel = this.cnSel;
            var pending = 0;
            var fixes = [];
            this.cnTabList().forEach(function (tab) {
                if (/error|alert/i.test(tab.key)) {
                    fixes = tab.actions.filter(function (a) {
                        return a.fixable;
                    }).map(function (a) {
                        return a.id;
                    });
                } else {
                    pending += tab.actions.length;
                }
            });
            var errors = this.cnData.rows.filter(function (row) {
                return !row.folder && RED[row.status] && (!sel || row.origin === sel);
            }).length;
            var banner = function (cls, text, label, action) {
                content.appendChild(h("div", {cls: "cn-banner " + cls}, [icon(cls ? "error" : "review"),
                    h("span", {cls: "cn-grow", text: text}), h("button", {cls: "cn-link", text: label,
                        onclick: action})]));
            };
            if (errors) {
                banner("cn-err", plural(errors, "error"), fixes.length ? "Fix Errors" : "Show Errors", function () {
                    if (fixes.length) {
                        me.cnFix(fixes);
                    } else {
                        me.cnSetStatusFilter("problems");
                    }
                });
            }
            if (pending) {
                banner("", "You have " + plural(pending, "action") + " pending", "Review", function () {
                    me.cnShowView("actions");
                });
            }
        },

        cnFix: function (ids) {
            if (this.cnJobState) {
                return;
            }
            this.cnJob("fix", {revision: this.cnActions.revision, ids: ids}, null, function (error) {
                if (error.code !== "stale") {
                    return false;
                }
                this.cnAlert("The list changed since it was shown. It has been reloaded: try again.");
                this.cnLoadItems();
                return true;
            });
        },

        /* The rows of the actions' files, selected and shown in the Files view. */
        cnShowRows: function (actions) {
            var marked = this.cnMarked = {};
            var wanted = [];
            actions.forEach(function (a) {
                (a.item_ids || []).forEach(function (id) {
                    marked[id] = true;
                    wanted.push(id);
                });
            });
            this.cnClosed = {};
            this.cnFilter = {type: "all", status: "all", search: ""};
            this.cnEls.search.value = "";
            this.cnEls.type.input.value = "all";
            this.cnShowView("files");
            for (var i = 0; this.cnList && i < this.cnTreeRows.length; i++) {
                if (marked[this.cnTreeRows[i].row.id]) {
                    this.cnCursor = this.cnAnchor = i;
                    this.cnList.reveal(i);
                    this.cnList.el.focus();
                    break;
                }
            }
        },

        cnShowActions: function () {
            var me = this;
            var content = this.cnEls.content;
            var tabs = this.cnTabList().filter(function (tab) {
                return tab.actions.length || /collection/i.test(tab.key);
            });
            var tab = tabs.filter(function (t) {
                return t.key.toLowerCase() === String(me.cnTab).toLowerCase();
            })[0] || tabs.filter(function (t) {
                return t.actions.length;
            })[0] || tabs[0];
            var entries = [];
            var groups = {};
            (tab ? tab.actions : []).forEach(function (action) {
                var key = "$" + action.media;
                if (!groups[key]) {
                    groups[key] = {media: action.media, actions: []};
                }
                groups[key].actions.push(action);
            });
            Object.keys(groups).forEach(function (key) {
                entries.push(groups[key]);
                groups[key].actions.forEach(function (action) {
                    entries.push({action: action, actions: [action]});
                });
            });
            var current = entries.filter(function (e) {
                return (e.action ? e.action.id : "$" + e.media) === me.cnAction;
            })[0];
            var fixIds = function (actions) {
                return actions.filter(function (a) {
                    return a.fixable;
                }).map(function (a) {
                    return a.id;
                });
            };
            var busy = !!this.cnJobState;
            var shortcuts = [["", "All shortcuts"]].concat(this.cnShortcuts.map(function (s) {
                return [s.path, s.name];
            }));
            var picker = select(shortcuts, this.cnSel, "Shortcut", function (value) {
                me.cnSelect(value);
            });
            content.appendChild(h("div", {cls: "cn-col cn-pad", style: "flex:none"}, [
                h("div", {cls: "cn-row"}, ["Shortcut", picker, h("span", {cls: "cn-grow"}),
                    btn("Select", function () {
                        me.cnShowRows(current.actions);
                    }, {disabled: !current}),
                    btn("Fix", function () {
                        me.cnFix(fixIds(current.actions));
                    }, {disabled: busy || !current || !fixIds(current.actions).length})]),
                h("div", {cls: "cn-tabs", role: "tablist"}, tabs.map(function (t) {
                    return h("button", {role: "tab", "aria-selected": String(t === tab),
                        text: t.title + " (" + num(t.actions.length) + ")", onclick: function () {
                            me.cnTab = t.key;
                            me.cnShowContent();
                        }});
                }))]));
            if (!tab) {
                this.cnMessageView("No pending actions");
                return;
            }
            var all = fixIds(tab.actions);
            var off = /collection/i.test(tab.key) && !this.cnActions.collections_active;
            content.appendChild(h("div", {cls: "cn-banner", style: "margin-top:0"}, [icon("review"),
                h("span", {cls: "cn-grow", text: off ? "Grouping films by collection is turned off." :
                    !tab.actions.length ? "No films to group: CleanName found no saga with several films that " +
                        "are still apart." : tab.explanation}),
                off ? btn("Turn On", function () {
                    me.cnJob("settings_save", {values: {collections_mode: "sequels"}});
                }, {disabled: busy}) : all.length ? btn("Fix All", function () {
                    me.cnFix(all);
                }, {disabled: busy}) : null]));
            if (!entries.length) {
                this.cnMessageView("No pending actions");
                return;
            }
            var list = this.cnList = vlist(ROW, function (i) {
                var entry = entries[i];
                var action = entry.action;
                var ids = fixIds(entry.actions);
                var text = action ? action.text + (action.hint ? " " + action.hint : "") :
                    entry.media + " (" + entry.actions.length + ")";
                return h("div", {cls: "cn-tr" + (i % 2 ? " cn-alt" : "") + (entry === current ? " cn-sel" : ""),
                    role: "row", "aria-selected": String(entry === current),
                    title: action ? text + "\n" + action.path : text}, [
                    h("div", {cls: "cn-c1" + (action ? "" : " cn-b"), style: "padding-left:" +
                        (action ? 34 : 12) + "px"}, [h("span", {cls: "cn-el", text: text})]),
                    h("div", {cls: "cn-c4 cn-dim", style: "width:30%"}, action ? [middle(action.folder)] : []),
                    h("div", {style: "width:54px;flex:none"}, ids.length ? [h("button", {cls: "cn-link",
                        text: "Fix", disabled: busy, onclick: function () {
                            me.cnFix(ids);
                        }})] : [])]);
            }, {cls: "cn-list", role: "grid", tabindex: "0", "aria-label": "Actions"});
            var pick = function (i) {
                current = entries[i];
                me.cnAction = current.action ? current.action.id : "$" + current.media;
                me.cnShowContent();
                me.cnList.el.focus();
                me.cnList.reveal(i);
            };
            list.el.addEventListener("click", function (e) {
                if (rowIndex(e) >= 0 && !isField(e.target)) {
                    pick(rowIndex(e));
                }
            });
            list.el.addEventListener("dblclick", function (e) {
                if (rowIndex(e) >= 0 && !isField(e.target)) {
                    me.cnShowRows(entries[rowIndex(e)].actions);
                }
            });
            list.el.addEventListener("keydown", function (e) {
                var i = entries.indexOf(current);
                var step = e.key === "ArrowDown" ? 1 : e.key === "ArrowUp" ? -1 : 0;
                if (step && entries[i + step]) {
                    e.preventDefault();
                    pick(i + step);
                }
            });
            content.appendChild(list.el);
            list.set(entries.length);
        },

        /* ---- Sizes view ---- */

        cnLoadSizes: function () {
            var seq = this.cnSizeSeq = (this.cnSizeSeq || 0) + 1;
            var path = this.cnZoom ? this.cnZoom[this.cnZoom.length - 1].path : this.cnSel;
            this.cnSizes = null;
            this.cnShowContent();
            this.cnApi("sizes", {path: path}, function (data) {
                if (seq === this.cnSizeSeq && this.cnView === "sizes") {
                    this.cnSizes = data;
                    this.cnShowContent();
                }
            });
        },

        cnMeasure: function () {
            if (!this.cnJobState) {
                this.cnJob("size_scan", {paths: this.cnSel ? [this.cnSel] : []});
            }
        },

        cnShowSizes: function () {
            var me = this;
            var content = this.cnEls.content;
            var data = this.cnSizes;
            this.cnChart = null;
            if (!data) {
                this.cnMessageView("Loading sizes…", h("span", {cls: "cn-spin"}));
                return;
            }
            var busy = !!this.cnJobState;
            var measure = function (label, cls) {
                return btn(label, function () {
                    me.cnMeasure();
                }, {disabled: busy || !me.cnShortcuts.length, cls: cls});
            };
            var root = data.root;
            if (!root) {
                this.cnMessageView(!this.cnShortcuts.length ? "No shortcuts yet" :
                    busy ? "Measuring…" : "Never measured", measure("Measure", "cn-primary"));
                return;
            }
            var missing = (data.missing || []).length;
            var stack = this.cnZoom || [{name: this.cnSel ? baseName(this.cnSel) : "All", path: this.cnSel}];
            var crumbs = h("nav", {cls: "cn-crumbs", "aria-label": "Path"});
            stack.forEach(function (step, i) {
                if (i) {
                    crumbs.appendChild(h("span", {text: "›"}));
                }
                crumbs.appendChild(i === stack.length - 1 ? h("span", {cls: "cn-b", text: step.name}) :
                    h("button", {text: step.name, onclick: function () {
                        me.cnZoomTo(stack.slice(0, i + 1));
                    }}));
            });
            var chart = h("div", {cls: "cn-chart"});
            var legend = h("div", {cls: "cn-legend"});
            content.appendChild(h("div", {cls: "cn-col cn-pad", style: "flex:1 1 0"}, [
                h("div", {cls: "cn-row"}, [h("span", {cls: "cn-grow cn-el cn-dim", text:
                    (data.measured_at ? "Measured " + date(data.measured_at) + " · " : "") + size(root.size) +
                    (missing ? " · " + missing + " never measured" : "")}), measure("Rescan")]),
                crumbs, h("div", {cls: "cn-row cn-grow", style: "align-items:stretch;gap:16px"}, [chart, legend])]));
            this.cnChart = {el: chart, root: root, stack: stack};
            var biggest = root.children.length ? root.children[0].size : 0;
            root.children.slice(0, 100).forEach(function (node, i) {
                var color = me.cnColor(i, 1, node.is_dir, false);
                var percent = root.size ? 100 * node.size / root.size : 0;
                legend.appendChild(h("button", {cls: "cn-leg", title: node.path, onclick: function () {
                    if (node.is_dir) {
                        me.cnZoomTo(stack.concat([{name: node.name, path: node.path, hue: me.cnHue(i)}]));
                    }
                }}, [h("div", {cls: "cn-row"}, [icon(node.is_dir ? "folder" : "file", 17),
                    h("span", {cls: "cn-grow cn-el", text: node.name}), h("span", {cls: "cn-dim",
                        style: "flex:none;font-size:12px", text: size(node.size) + " · " +
                        (percent && percent < 1 ? "<1" : Math.round(percent)) + "%"})]),
                    h("div", {cls: "cn-bar"}, [h("i", {style: "width:" + (biggest ? 100 * node.size / biggest : 0) +
                        "%;background:" + color})])]));
            });
            this.cnDrawSizes();
        },

        cnZoomTo: function (stack) {
            this.cnZoom = stack.length > 1 ? stack : null;
            this.cnLoadSizes();
        },

        /* Hue of the i-th part of the first ring; a zoomed view keeps the hue of the part it came from. */
        cnHue: function (i) {
            if (this.cnZoom) {
                return this.cnZoom[1].hue;
            }
            var count = this.cnSizes.root.children.length;
            return (205 + (count <= 18 ? i * 360 / Math.max(count, 1) : i * 137.508)) % 360;
        },

        cnColor: function (i, depth, isDir, other) {
            var dark = window.matchMedia && window.matchMedia("(prefers-color-scheme:dark)").matches;
            var level = depth - 1;
            if (other) {
                return "hsl(0,0%," + ((dark ? 40 : 74) + 3 * level) + "%)";
            }
            var sat = (dark ? 56 : 62) - 5 * level;
            var light = (dark ? 44 : 50) + 6 * level;
            return "hsl(" + this.cnHue(i) + "," + (isDir ? sat : sat * 0.3) + "%," + (isDir ? light : light + 2) +
                "%)";
        },

        cnDrawSizes: function () {
            var me = this;
            var chart = this.cnChart;
            if (!chart || !chart.el.parentNode) {
                return;
            }
            var width = chart.el.clientWidth;
            var height = chart.el.clientHeight;
            var outer = Math.min(width, height) / 2 - 8;
            empty(chart.el);
            if (outer < 40) {
                return;
            }
            var center = outer * 0.27;
            var thick = (outer - center) / 4;
            var cx = width / 2;
            var cy = height / 2;
            var picture = svg("svg", {viewBox: "0 0 " + width + " " + height, role: "img",
                "aria-label": "Sizes of " + chart.stack[chart.stack.length - 1].name});
            var labels = [];
            var point = function (r, deg) {
                var a = deg * Math.PI / 180;
                return (cx + r * Math.sin(a)) + " " + (cy - r * Math.cos(a));
            };
            var sector = function (node, depth, start, span, top, trail) {
                var r0 = center + (depth - 1) * thick;
                var r1 = r0 + thick;
                var end = start + Math.min(span, 359.99);
                var big = span > 180 ? 1 : 0;
                var color = me.cnColor(top, depth, node.is_dir, node.other);
                var open = node.is_dir && !node.other;
                var path = svg("path", {"class": "cn-arc" + (open ? " cn-open" : ""), fill: color,
                    d: "M" + point(r1, start) + "A" + r1 + " " + r1 + " 0 " + big + " 1 " + point(r1, end) +
                        "L" + point(r0, end) + "A" + r0 + " " + r0 + " 0 " + big + " 0 " + point(r0, start) + "Z"});
                var tip = svg("title");
                tip.textContent = node.name + " — " + size(node.size);
                path.appendChild(tip);
                if (open) {
                    path.addEventListener("click", function () {
                        var hue = me.cnHue(top);
                        me.cnZoomTo(chart.stack.concat(trail.map(function (n) {
                            return {name: n.name, path: n.path, hue: hue};
                        })));
                    });
                }
                picture.appendChild(path);
                var middleR = r0 + thick / 2;
                var mid = start + span / 2;
                var length = span * Math.PI / 180 * middleR;
                // the text stays horizontal: how much of the arc and of the ring it may cross depends on the angle
                var room = Math.min(length / Math.max(0.01, Math.abs(Math.cos(mid * Math.PI / 180))),
                    thick / Math.max(0.01, Math.abs(Math.sin(mid * Math.PI / 180)))) - 8;
                if (room >= 46 && length >= 16) {
                    var at = point(middleR, mid).split(" ");
                    var max = Math.floor(room / 6);
                    var text = svg("text", {x: at[0], y: +at[1] + 4, "text-anchor": "middle", "font-size": 11,
                        fill: "#fff", "pointer-events": "none"});
                    text.textContent = node.name.length <= max ? node.name :
                        node.name.slice(0, Math.ceil(max / 2) - 1) + "…" + node.name.slice(-Math.floor(max / 2));
                    labels.push(text);
                }
            };
            var walk = function (node, depth, start, span, top, trail) {
                if (depth > 4 || !node.size) {
                    return;
                }
                var scale = span / node.size;
                var other = 0;
                var at = start;
                (node.children || []).forEach(function (child, i) {
                    var part = child.size * scale;
                    var mine = depth === 1 ? i : top;
                    if (part < 1.5) {
                        other += child.size;
                        return;
                    }
                    sector(child, depth, at, part, mine, trail.concat([child]));
                    walk(child, depth + 1, at, part, mine, trail.concat([child]));
                    at += part;
                });
                if (other * scale > 0.3) {
                    sector({name: "Smaller items", size: other, other: true}, depth, at, other * scale, top, []);
                }
            };
            walk(chart.root, 1, 0, 360, 0, []);
            labels.forEach(function (label) {
                picture.appendChild(label);
            });
            var back = chart.stack.length > 1;
            var disc = svg("circle", {cx: cx, cy: cy, r: center - 2, fill: "var(--alt)", stroke: "var(--sep)"});
            if (back) {
                disc.style.cursor = "pointer";
                disc.addEventListener("click", function () {
                    me.cnZoomTo(chart.stack.slice(0, -1));
                });
            }
            picture.appendChild(disc);
            var name = chart.stack[chart.stack.length - 1].name;
            var fit = Math.max(8, Math.floor(center * 1.6 / 8));
            [[name.length > fit ? name.slice(0, fit - 1) + "…" : name, -4, 700], [size(chart.root.size), 14, 400],
                [back ? "‹ Back" : "", 30, 400]].forEach(function (line) {
                var text = svg("text", {x: cx, y: cy + line[1], "text-anchor": "middle", fill: "var(--text)",
                    "font-weight": line[2], "font-size": 13, "pointer-events": "none"});
                text.textContent = line[0];
                picture.appendChild(text);
            });
            chart.el.appendChild(picture);
        },

        /* ---- menus and sheets ---- */

        /* `items`: [label, action, disabled] or null for a separator. `anchor`: a button or a mouse event. */
        cnMenu: function (anchor, items) {
            var me = this;
            this.cnCloseMenu();
            var menu = h("div", {cls: "cn-menu", role: "menu"}, items.map(function (item) {
                return item ? h("button", {role: "menuitem", text: item[0], disabled: item[2], onclick: function () {
                    me.cnCloseMenu();
                    item[1]();
                }}) : h("hr");
            }));
            var back = document.activeElement;
            menu.addEventListener("keydown", function (e) {
                var buttons = Array.prototype.filter.call(menu.querySelectorAll("button"), function (b) {
                    return !b.disabled;
                });
                var i = buttons.indexOf(document.activeElement);
                if (e.key === "Escape" || e.key === "Tab") {
                    me.cnCloseMenu();
                    if (back && back.focus) {
                        back.focus();
                    }
                } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                    i += e.key === "ArrowDown" ? 1 : -1;
                    if (buttons.length) {
                        buttons[(i + buttons.length) % buttons.length].focus();
                    }
                } else {
                    return;
                }
                e.preventDefault();
                e.stopPropagation();
            });
            this.cnRoot.appendChild(menu);
            var box = this.cnRoot.getBoundingClientRect();
            var x = anchor.clientX;
            var y = anchor.clientY;
            if (anchor.getBoundingClientRect) {
                var rect = anchor.getBoundingClientRect();
                x = rect.left;
                y = rect.bottom + 4;
            }
            menu.style.left = Math.max(4, Math.min(x - box.left, box.width - menu.offsetWidth - 4)) + "px";
            menu.style.top = Math.max(4, Math.min(y - box.top, box.height - menu.offsetHeight - 4)) + "px";
            var first = menu.querySelector("button:not(:disabled)");
            if (first) {
                first.focus();
            }
            var outside = function (e) {
                if (!menu.contains(e.target)) {
                    me.cnCloseMenu();
                }
            };
            document.addEventListener("mousedown", outside, true);
            this.cnMenuState = {el: menu, outside: outside};
        },

        cnCloseMenu: function () {
            var menu = this.cnMenuState;
            if (menu) {
                this.cnMenuState = null;
                document.removeEventListener("mousedown", menu.outside, true);
                if (menu.el.parentNode) {
                    menu.el.parentNode.removeChild(menu.el);
                }
            }
        },

        /* A modal sheet over the window. `buttons`: {label, action, primary, danger, disabled, keep, left}. */
        cnSheet: function (cfg) {
            var me = this;
            var sheet = {};
            var back = document.activeElement;
            sheet.body = h("div", {cls: "cn-body"}, cfg.body);
            sheet.foot = h("div", {cls: "cn-foot"});
            sheet.buttons = (cfg.buttons || []).map(function (spec) {
                var el = btn(spec.label, function () {
                    if (!spec.keep) {
                        sheet.close();
                    }
                    if (spec.action) {
                        spec.action.call(me, sheet);
                    }
                }, {cls: spec.danger ? "cn-danger" : spec.primary ? "cn-primary" : "", disabled: spec.disabled});
                if (spec.left) {
                    el.style.marginRight = "auto";
                }
                sheet.foot.appendChild(el);
                return el;
            });
            var box = h("div", {cls: "cn-sheet", role: "dialog", "aria-modal": "true", "aria-label": cfg.title,
                tabindex: "-1", style: "width:" + (cfg.width || 440) + "px" +
                    (cfg.height ? ";height:" + cfg.height + "px" : "")},
                [h("h2", {text: cfg.title}), sheet.body, sheet.foot]);
            sheet.veil = h("div", {cls: "cn-veil"}, [box]);
            sheet.close = function () {
                var i = me.cnSheets.indexOf(sheet);
                if (i < 0) {
                    return;
                }
                me.cnSheets.splice(i, 1);
                me.cnRoot.removeChild(sheet.veil);
                if (cfg.onClose) {
                    cfg.onClose.call(me);
                }
                if (back && back.focus && document.contains(back)) {
                    back.focus();
                }
            };
            sheet.veil.addEventListener("keydown", function (e) {
                if (e.key === "Escape") {
                    e.preventDefault();
                    sheet.close();
                } else if (e.key === "Tab") {
                    var all = Array.prototype.filter.call(box.querySelectorAll(
                        "button,input,select,[tabindex=\"0\"]"), function (el) {
                        return !el.disabled && el.offsetParent !== null;
                    });
                    var i = all.indexOf(document.activeElement) + (e.shiftKey ? -1 : 1);
                    e.preventDefault();
                    if (all.length) {
                        all[(i + all.length) % all.length].focus();
                    }
                }
                e.stopPropagation();
            });
            // a focused control that is redrawn or hidden would leave the keys to the page behind
            sheet.veil.addEventListener("focusout", function (e) {
                var was = e.target;
                setTimeout(function () {
                    if (me.cnSheets[me.cnSheets.length - 1] === sheet && document.activeElement === document.body &&
                            (was.offsetParent === null || was.disabled)) {
                        box.focus();
                    }
                }, 0);
            });
            this.cnRoot.appendChild(sheet.veil);
            this.cnSheets.push(sheet);
            var focus = Array.prototype.filter.call(sheet.body.querySelectorAll("input,[tabindex=\"0\"]"),
                function (el) {
                    return !el.disabled && el.offsetParent !== null;
                })[0] || sheet.foot.querySelector("button:last-child:not(:disabled)") || box;
            focus.focus();
            return sheet;
        },

        cnAlert: function (message) {
            this.cnSheet({title: "CleanName", body: [h("div", {cls: "cn-wrap", text: message})],
                buttons: [{label: "OK", primary: true}]});
        },

        cnConfirm: function (message, label, yes) {
            this.cnSheet({title: "CleanName", body: [h("div", {cls: "cn-wrap", text: message})],
                buttons: [{label: "Cancel"}, {label: label, primary: true, action: function () {
                    yes.call(this);
                }}]});
        },

        /* The one folder chooser: callback(path) for a writable folder. */
        cnChooseFolder: function (title, startPath, callback) {
            var me = this;
            var panel = h("div", {cls: "cn-panel cn-fill", role: "tree", tabindex: "0", "aria-label": "Folders"});
            var root = {path: "", open: true};
            var chosen = null;
            var shown = [];
            var sheet;
            var load = function (node) {
                node.loading = true;
                me.cnApi("browse", {path: node.path}, function (data) {
                    node.loading = false;
                    node.kids = data.folders;
                    node.kids.forEach(function (kid) {
                        if (startPath && kid.path === startPath) {
                            chosen = kid;
                        } else if (startPath && inside(startPath, kid.path)) {
                            toggle(kid);
                        }
                    });
                    draw();
                }, function (error) {
                    node.loading = false;
                    node.open = false;
                    draw();
                    me.cnAlert(error.message || error.code);
                    return true;
                });
            };
            var toggle = function (node) {
                if (node.readable) {
                    node.open = !node.open;
                    if (node.open && !node.kids && !node.loading) {
                        load(node);
                    }
                    draw();
                }
            };
            var choose = function () {
                if (chosen && chosen.writable) {
                    sheet.close();
                    callback.call(me, chosen.path);
                }
            };
            var draw = function () {
                var top = panel.scrollTop;
                shown = [];
                empty(panel);
                var walk = function (node, depth) {
                    if (node.loading) {
                        panel.appendChild(h("div", {cls: "cn-line", style: "padding-left:" + (30 + depth * 18) +
                            "px"}, [h("span", {cls: "cn-spin"}), h("span", {cls: "cn-dim", text: "Loading…"})]));
                    }
                    (node.kids || []).forEach(function (kid) {
                        shown.push(kid);
                        var twist = h("span", {cls: "cn-twist"},
                            kid.readable ? [icon(kid.open ? "down" : "right", 14)] : []);
                        twist.addEventListener("click", function (e) {
                            e.stopPropagation();
                            toggle(kid);
                        });
                        panel.appendChild(h("div", {cls: "cn-line", role: "treeitem", "data-path": kid.path,
                            "aria-selected": String(chosen === kid), "aria-level": depth + 1,
                            "aria-expanded": kid.readable ? String(!!kid.open) : null,
                            style: "padding-left:" + (8 + depth * 18) + "px", onclick: function () {
                                chosen = kid;
                                draw();
                                panel.focus();
                            }, ondblclick: choose}, [twist, icon("folder"),
                            h("span", {cls: "cn-el" + (kid.writable ? "" : " cn-dim"), text: kid.name}),
                            kid.writable ? null : h("span", {cls: "cn-dim", text: "(no write access)",
                                style: "flex:none"})]));
                        if (kid.open) {
                            walk(kid, depth + 1);
                        }
                    });
                };
                walk(root, 0);
                panel.scrollTop = top;
                if (sheet) {
                    sheet.buttons[1].disabled = !(chosen && chosen.writable);
                }
            };
            panel.addEventListener("keydown", function (e) {
                var i = shown.indexOf(chosen);
                if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                    chosen = shown[Math.max(0, Math.min(shown.length - 1, i + (e.key === "ArrowDown" ? 1 : -1)))];
                    draw();
                    var line = panel.querySelector("[aria-selected=true]");
                    if (line) {
                        line.scrollIntoView({block: "nearest"});
                    }
                } else if (chosen && (e.key === "ArrowRight" && !chosen.open ||
                        e.key === "ArrowLeft" && chosen.open)) {
                    toggle(chosen);
                } else if (e.key === "Enter") {
                    choose();
                } else {
                    return;
                }
                e.preventDefault();
            });
            sheet = this.cnSheet({title: title, width: 540, height: 460, body: [panel,
                h("div", {cls: "cn-note", text: PERMISSIONS})], buttons: [{label: "Cancel"},
                {label: "Choose", primary: true, keep: true, disabled: true, action: choose}]});
            load(root);
            draw();
        },

        /* ---- Settings ---- */

        cnSettings: function (section) {
            this.cnApi("settings", {}, function (data) {
                this.cnChoices = data.choices;
                this.cnShowSettings(data, section);
            });
        },

        cnShowSettings: function (data, section) {
            var me = this;
            var values = data.values;
            var choices = data.choices;
            var inputs = {};
            var pages = {};
            var nav = h("div", {cls: "cn-col cn-nav", role: "tablist"});
            var page = h("div", {cls: "cn-col cn-grow", style: "gap:14px;overflow:auto;padding:2px 4px"});
            var sheet;
            var token = h("input", {cls: "cn-input", type: "password", autocomplete: "new-password",
                "aria-label": "TMDB token",
                placeholder: data.token_set ? "A token is saved. Type to replace it." : "No token saved"});
            var field = function (label, control, note) {
                return h("div", {cls: "cn-field"}, [h("span", {text: label}), control,
                    note ? h("span", {cls: "cn-note", text: note}) : null]);
            };
            var choice = function (key, label, note, list) {
                var control = select(list || choices[key], values[key], label);
                inputs[key] = control.input;
                return field(label, control, note);
            };
            var text = function (key, label, note) {
                inputs[key] = h("input", {cls: "cn-input", type: "text", value: values[key], "aria-label": label});
                return field(label, inputs[key], note);
            };
            var check = function (key, label, note) {
                var box = inputs[key] = checkbox(!!values[key], label, function () {
                    var on = box.getAttribute("aria-checked") !== "true";
                    box.setAttribute("aria-checked", String(on));
                    empty(box);
                    if (on) {
                        box.appendChild(icon("check", 12));
                    }
                });
                return field(label, h("div", {}, [box]), note);
            };
            var presets = choices.preset.filter(function (c) {
                return c[0] !== "";
            });
            pages.Naming = [
                choice("preset", "Naming preset", "The style of the new names.",
                    values.preset === "" ? [["", "Custom"]].concat(presets) : presets),
                check("movie_folders", "Movie folders", "Each film gets a folder of its own."),
                choice("title_case", "Title case", "How titles are capitalised."),
                choice("word_separator", "Word separator", "What is written between words."),
                text("colon_replacement", "Replace “:” with", "A colon is not allowed in file names.")];
            pages.Collections = [
                choice("collections_mode", "Group films", "Proposes to put the films of a saga together in one " +
                    "“… Collection” folder. Nothing moves until you click Fix or Apply."),
                choice("collections_sort", "Order", "By release date: the year is written before the title of " +
                    "each film folder.")];
            pages["Online lookup"] = [
                check("online_enabled", "Online metadata", "Allow lookups on TMDB."),
                field("TMDB token", token, "API read access token (v4)."),
                data.token_set ? field("", h("div", {}, [btn("Remove token", function () {
                    me.cnConfirm("Remove the saved TMDB token?", "Remove", function () {
                        sheet.close();
                        me.cnSaveSettings({values: {}, token: ""});
                    });
                }, {disabled: !!this.cnJobState})])) : null,
                text("language", "Language", "Language of the titles, such as en-US."),
                check("replace_episode_titles", "Episode titles", "Replace episode titles with the online ones."),
                h("div", {cls: "cn-note", text: TMDB})];
            pages.Clean = [choice("cleanup_action", "Action", "What Clean does with useless files. Deleting " +
                "permanently cannot be undone.")];
            var show = function (name) {
                Array.prototype.forEach.call(nav.childNodes, function (b) {
                    b.setAttribute("aria-selected", String(b.textContent === name));
                    if (b.textContent === name) {
                        b.focus();
                    }
                });
                Array.prototype.forEach.call(page.childNodes, function (el) {
                    el.classList.toggle("cn-hidden", el.getAttribute("data-page") !== name);
                });
            };
            Object.keys(pages).forEach(function (name) {
                nav.appendChild(h("button", {role: "tab", text: name, onclick: function () {
                    show(name);
                }}));
                page.appendChild(h("div", {cls: "cn-col", style: "gap:14px", "data-page": name}, pages[name]));
            });
            sheet = this.cnSheet({title: "Settings", width: 720, height: 500, body: [
                h("div", {cls: "cn-row cn-fill", style: "align-items:stretch;gap:20px"}, [nav, page])],
                buttons: [{label: "Cancel"}, {label: "Save", primary: true, disabled: !!this.cnJobState,
                    action: function () {
                        var changes = {values: {}};
                        Object.keys(inputs).forEach(function (key) {
                            var input = inputs[key];
                            var value = input.getAttribute("role") === "checkbox" ?
                                input.getAttribute("aria-checked") === "true" : input.value;
                            var before = input.getAttribute("role") === "checkbox" ? !!values[key] : values[key];
                            if (value !== before && !(key === "preset" && value === "")) {
                                changes.values[key] = value;
                            }
                        });
                        if (token.value) {
                            changes.token = token.value;
                        }
                        if (Object.keys(changes.values).length || changes.token) {
                            me.cnSaveSettings(changes);
                        }
                    }}]});
            show(section);
        },

        cnSaveSettings: function (changes) {
            this.cnJob("settings_save", changes, function (last) {
                if (!last || last.ok) {
                    this.cnMessage = {text: "Settings saved."};
                    this.cnShowFooter();
                } else {
                    this.cnAlert(last.message);
                }
            });
        },

        /* ---- Operation history ---- */

        cnHistory: function () {
            var me = this;
            var batches = h("div", {cls: "cn-panel cn-fill", role: "listbox", tabindex: "0",
                "aria-label": "Operations"});
            var detail = h("div", {cls: "cn-panel cn-fill"});
            var list = [];
            var current = null;
            var sheet;
            var line = function (batch) {
                return h("button", {cls: "cn-line", role: "option", "aria-selected": String(current === batch),
                    onclick: function () {
                        pick(batch);
                    }}, [h("span", {style: "width:130px;flex:none", text: date(batch.created_at)}),
                    h("span", {cls: "cn-grow cn-el", text: KINDS[batch.kind] || batch.kind}),
                    h("span", {cls: "cn-dim", text: batch.done + " done" + (batch.failed ? ", " + batch.failed +
                        " failed" : "") + (batch.skipped ? ", " + batch.skipped + " skipped" : "")}),
                    h("span", {cls: batch.complete ? "cn-dim" : "cn-bad", style: "width:74px;flex:none", text:
                        batch.undone ? "Undone" : batch.complete ? "Complete" : "Incomplete"})]);
            };
            var draw = function () {
                var top = batches.scrollTop;
                empty(batches);
                list.forEach(function (batch) {
                    batches.appendChild(line(batch));
                });
                if (!list.length) {
                    batches.appendChild(h("div", {cls: "cn-line cn-dim", text: "No history yet."}));
                }
                batches.scrollTop = top;
                sheet.buttons[0].disabled = !(current && current.undoable) || !!me.cnJobState;
            };
            var pick = function (batch) {
                current = batch;
                draw();
                empty(detail).appendChild(h("div", {cls: "cn-line"}, [h("span", {cls: "cn-spin"})]));
                me.cnApi("history_detail", {id: batch.id}, function (data) {
                    if (current !== batch) {
                        return;
                    }
                    empty(detail);
                    data.ops.slice(0, 500).forEach(function (op) {
                        detail.appendChild(h("div", {cls: "cn-line", style: "display:block"}, [
                            h("div", {cls: "cn-wrap", text: op.source}),
                            h("div", {cls: "cn-wrap cn-dim", text: "→ " + op.target + " · " + op.state +
                                (op.message ? " · " + op.message : "")})]));
                    });
                    if (data.ops.length > 500) {
                        detail.appendChild(h("div", {cls: "cn-line cn-dim",
                            text: plural(data.ops.length - 500, "more operation")}));
                    }
                });
            };
            sheet = this.cnSheet({title: "Operation History", width: 760, height: 600, body: [batches, detail],
                buttons: [{label: "Undo…", keep: true, disabled: true, left: true, action: function () {
                    var batch = current;
                    me.cnConfirm((batch.kind === "cleanup" ? "Restore this cleanup" : "Undo this operation") +
                        " (" + plural(batch.done, "operation") + ", " + date(batch.created_at) + ")? Files changed " +
                        "or moved since then are skipped and reported.", "Undo", function () {
                        sheet.close();
                        me.cnJob("undo", {id: batch.id});
                    });
                }}, {label: "Close", primary: true}]});
            detail.appendChild(h("div", {cls: "cn-line cn-dim", text: "Select an operation to see its files."}));
            this.cnApi("history", {}, function (data) {
                list = data.batches;
                draw();
            });
        },

        /* ---- Watched folders ---- */

        cnWatch: function () {
            var me = this;
            var folders = h("div", {cls: "cn-panel", role: "listbox", "aria-label": "Watched folders",
                style: "max-height:150px;flex:none"});
            var entries = h("div", {cls: "cn-panel cn-fill"});
            var log = h("div", {cls: "cn-panel cn-fill cn-wrap cn-hidden", style: "padding:8px 10px"});
            var status = h("div", {cls: "cn-note cn-wrap"});
            var data = null;
            var index = -1;
            var open = true;
            var sheet;
            var choice = function (key, value) {
                var found = ((me.cnChoices[key]) || []).filter(function (c) {
                    return c[0] === value;
                })[0];
                return found ? found[1] : value;
            };
            var show = function (answer) {
                data = answer;
                if (!open) {
                    return;
                }
                if (index >= data.folders.length) {
                    index = -1;
                }
                var errors = (data.errors || []).join(" ");
                status.textContent = (data.paused ? "Paused. " : "") + (data.status || "") +
                    (errors ? " " + errors : "");
                status.classList.toggle("cn-bad", !!errors);
                empty(folders);
                data.folders.forEach(function (folder, i) {
                    folders.appendChild(h("button", {cls: "cn-line", role: "option",
                        "aria-selected": String(i === index), title: folder.path + " → " +
                            (folder.destination || "In place"), onclick: function () {
                            index = i;
                            show(data);
                        }}, [icon("gold"), h("span", {cls: "cn-grow cn-el", text: folder.path}),
                        h("span", {cls: "cn-grow cn-el cn-dim", text: "→ " + (folder.destination || "In place")}),
                        h("span", {cls: "cn-dim", style: "flex:none", text: choice("watch_type", folder.type) +
                            " · " + choice("watch_preset", folder.preset) + (folder.enabled ? "" : " · off")})]));
                });
                if (!data.folders.length) {
                    folders.appendChild(h("div", {cls: "cn-line cn-dim",
                        text: "No watched folder. Add one to organise new downloads automatically."}));
                }
                empty(entries);
                data.entries.forEach(function (entry) {
                    var act = function (action) {
                        return h("button", {cls: "cn-link", text: action === "watch_retry" ? "Retry" : "Accept",
                            onclick: function () {
                                me.cnApi(action, {id: entry.id}, load);
                            }});
                    };
                    entries.appendChild(h("div", {cls: "cn-line"}, [
                        h("div", {cls: "cn-grow"}, [h("div", {cls: "cn-el", title: entry.path, text: entry.path}),
                            h("div", {cls: "cn-el cn-note", title: entry.message, text: entry.state + " · " +
                                entry.message + " · " + date(entry.updated)})]),
                        act("watch_retry"), entry.state === "held" ? act("watch_accept") : null]));
                });
                if (!data.entries.length) {
                    entries.appendChild(h("div", {cls: "cn-line cn-dim", text: "No entry yet."}));
                }
                log.textContent = (data.events || []).map(function (e) {
                    return date(e.at) + "  " + e.level + "  " + e.path + "  " + e.message;
                }).join("\n") || "No event yet.";
                sheet.buttons[1].disabled = sheet.buttons[2].disabled = index < 0 || !!me.cnJobState;
                sheet.buttons[0].disabled = !!me.cnJobState;
                sheet.buttons[3].textContent = data.paused ? "Resume" : "Pause";
            };
            var load = function () {
                clearTimeout(me.cnWatchTimer);
                var next = function () {
                    if (open) {
                        clearTimeout(me.cnWatchTimer);
                        me.cnWatchTimer = setTimeout(load, 5000);
                    }
                };
                me.cnApi("watch", {}, function (answer) {
                    show(answer);
                    next();
                }, function (error) {
                    status.textContent = "Cannot load: " + (error.message || error.code);
                    status.classList.add("cn-bad");
                    next();
                    return true;
                });
            };
            sheet = this.cnSheet({title: "Watched Folders", width: 760, height: 600, body: [status, folders, entries,
                log], onClose: function () {
                    open = false;
                    clearTimeout(this.cnWatchTimer);
                }, buttons: [
                    {label: "Add…", keep: true, disabled: true, action: function () {
                        me.cnFolderSheet(data, -1, show);
                    }},
                    {label: "Edit…", keep: true, disabled: true, action: function () {
                        me.cnFolderSheet(data, index, show);
                    }},
                    {label: "Remove", keep: true, disabled: true, action: function () {
                        var list = data.folders.slice();
                        var gone = list.splice(index, 1)[0];
                        me.cnConfirm("Stop watching “" + gone.path + "”? No file is touched.", "Remove", function () {
                            index = -1;
                            me.cnApi("watch_save", {folders: list}, show);
                        });
                    }},
                    {label: "Pause", keep: true, left: true, action: function () {
                        if (data) {
                            me.cnApi("watch_pause", {value: !data.paused}, load);
                        }
                    }},
                    {label: "Log", keep: true, action: function () {
                        log.classList.toggle("cn-hidden");
                        entries.classList.toggle("cn-hidden");
                    }},
                    {label: "Close", primary: true}]});
            load();
        },

        cnFolderSheet: function (data, index, saved) {
            var me = this;
            var choices = this.cnChoices;
            if (!data || !choices.watch_type) {
                return;
            }
            var old = index >= 0 ? data.folders[index] : null;
            var value = Ext.apply({path: "", destination: null, type: choices.watch_type[0][0], collections: "off",
                preset: choices.watch_preset[0][0], enabled: true}, old);
            var input = function (label, text, placeholder) {
                return h("input", {cls: "cn-input cn-grow", type: "text", readonly: true, value: text,
                    placeholder: placeholder, "aria-label": label});
            };
            var path = input("Folder", value.path, "Choose a folder");
            var destination = input("Destination", value.destination || "", "Empty: organise in place");
            var picker = function (target) {
                return btn("Choose…", function () {
                    me.cnChooseFolder("Choose a Folder", target.value || path.value, function (chosen) {
                        target.value = chosen;
                    });
                });
            };
            var type = select(choices.watch_type, value.type, "Type");
            var collections = select(choices.collections_mode, value.collections, "Collections");
            var preset = select(choices.watch_preset, value.preset, "Naming");
            var enabled = value.enabled;
            var box = checkbox(enabled, "Enabled", function () {
                enabled = !enabled;
                box.setAttribute("aria-checked", String(enabled));
                empty(box);
                if (enabled) {
                    box.appendChild(icon("check", 12));
                }
            });
            var field = function (label, control) {
                return h("div", {cls: "cn-field"}, [h("span", {text: label}), control]);
            };
            this.cnSheet({title: old ? "Edit watched folder" : "Add watched folder", width: 580, body: [
                field("Folder", h("div", {cls: "cn-row"}, [path, picker(path)])),
                field("Destination", h("div", {cls: "cn-row"}, [destination, picker(destination),
                    btn("Clear", function () {
                        destination.value = "";
                    })])),
                field("Type", type), field("Collections", collections), field("Naming", preset),
                field("Enabled", h("div", {}, [box])),
                h("div", {cls: "cn-note", text: "Every safe entry is organised without asking, including those " +
                    "already in the folder. Removing a watched folder only stops watching it: no file is touched."})],
                buttons: [{label: "Cancel"}, {label: "Save", primary: true, keep: true, action: function (sheet) {
                    if (!path.value) {
                        me.cnAlert("Choose the folder to watch.");
                        return;
                    }
                    var list = data.folders.slice();
                    list.splice(index >= 0 ? index : list.length, index >= 0 ? 1 : 0, {path: path.value,
                        destination: destination.value || null, type: type.input.value,
                        collections: collections.input.value, preset: preset.input.value, enabled: enabled});
                    me.cnApi("watch_save", {folders: list}, function (answer) {
                        sheet.close();
                        saved(answer);
                    });
                }}]});
        },

        /* ---- Clean ---- */

        cnClean: function (path) {
            var me = this;
            if (this.cnJobState) {
                this.cnAlert("CleanName is busy with another task. Try again when it has finished.");
                return;
            }
            var chosen = {};
            var shortcuts = this.cnShortcuts.filter(function (s) {
                return s.available;
            });
            shortcuts.forEach(function (s) {
                chosen[s.path] = !path || s.path === path;
            });
            var lines = h("div", {cls: "cn-panel cn-fill"});
            var scan;
            var draw = function () {
                empty(lines);
                shortcuts.forEach(function (s) {
                    lines.appendChild(h("div", {cls: "cn-line"}, [checkbox(chosen[s.path], s.name, function () {
                        chosen[s.path] = !chosen[s.path];
                        draw();
                    }), icon("folder"), h("span", {text: s.name}), h("span", {cls: "cn-grow cn-el cn-dim",
                        text: s.path})]));
                });
                if (scan) {
                    scan.buttons[1].disabled = !shortcuts.some(function (s) {
                        return chosen[s.path];
                    });
                }
            };
            draw();
            scan = this.cnSheet({title: "Clean", width: 600, height: 420, body: [
                h("div", {cls: "cn-note", text: "Finds useless files (system files, web shortcuts, release " +
                    "checks, logs…). Scanning never changes anything: files only move when you click Clean."}),
                lines], buttons: [{label: "Close"}, {label: "Scan", primary: true, action: function () {
                    var paths = shortcuts.map(function (s) {
                        return s.path;
                    }).filter(function (p) {
                        return chosen[p];
                    });
                    this.cnRunSheet("Scanning folders…", "cleanup_scan", {paths: paths}, function (last) {
                        if (last && !last.ok) {
                            this.cnAlert(last.message);
                            return;
                        }
                        this.cnApi("cleanup", {}, function (data) {
                            if (data) {
                                this.cnCleanResult(data);
                            } else {
                                this.cnAlert("Files moved since the scan. Scan again.");
                            }
                        });
                    });
                }}]});
        },

        /* A job watched from a sheet: `done(last)` once it has ended. */
        cnRunSheet: function (title, action, params, done) {
            var text = h("span", {cls: "cn-grow cn-el", text: "Starting…"});
            var sheet = this.cnSheet({title: title, width: 500, body: [h("div", {cls: "cn-row", role: "status"},
                [h("span", {cls: "cn-spin"}), text])], onClose: function () {
                    this.cnSheetProgress = null;
                }, buttons: [{label: "Cancel", keep: true, action: function () {
                    this.cnCancelJob();
                }}]});
            this.cnSheetProgress = text;
            this.cnJob(action, params, function (last) {
                sheet.close();
                done.call(this, last);
            }, function () {
                sheet.close();
                return false;
            });
        },

        cnCleanResult: function (data) {
            var me = this;
            var picked = {};
            var closed = {};
            var rows = [];
            var action = data.default_action;
            var sheet;
            var all = [];
            data.groups.forEach(function (level) {
                level.entries = [];
                level.categories.forEach(function (category) {
                    category.entries.forEach(function (entry) {
                        picked[entry.id] = entry.selected;
                        level.entries.push(entry);
                        all.push(entry);
                    });
                });
            });
            var chosen = function () {
                return all.filter(function (e) {
                    return picked[e.id];
                });
            };
            var total = function (entries) {
                return size(entries.reduce(function (n, e) {
                    return n + (e.size || 0);
                }, 0));
            };
            var summary = h("div", {role: "status"});
            var word = h("input", {cls: "cn-input", type: "text", placeholder: "Type DELETE to confirm",
                "aria-label": "Type DELETE to confirm", style: "width:200px", oninput: function () {
                    update();
                }});
            var modes = h("div", {cls: "cn-seg", role: "group", "aria-label": "Action"},
                [["quarantine", "Move to Quarantine"], ["delete", "Delete permanently"]].map(function (mode) {
                    return h("button", {"data-mode": mode[0], text: mode[1], onclick: function () {
                        action = mode[0];
                        update();
                    }});
                }));
            var update = function () {
                var files = chosen();
                summary.textContent = plural(files.length, "file") + " selected · " + total(files) + " · " +
                    data.protected.length + " protected · " + plural(data.errors.length, "error");
                Array.prototype.forEach.call(modes.childNodes, function (b) {
                    b.setAttribute("aria-pressed", String(b.getAttribute("data-mode") === action));
                });
                word.classList.toggle("cn-hidden", action !== "delete");
                sheet.buttons[1].textContent = "Clean " + plural(files.length, "File");
                sheet.buttons[1].disabled = !files.length || (action === "delete" && word.value !== "DELETE");
            };
            var list = vlist(30, function (i) {
                var row = rows[i];
                var entry = row.entry;
                var entries = entry ? [entry] : row.group.entries;
                var on = entries.filter(function (e) {
                    return picked[e.id];
                }).length;
                var state = !on ? false : on === entries.length ? true : "mixed";
                var label = entry ? entry.name : row.group.title + " · " + plural(entries.length, "file") + " · " +
                    total(entries);
                var twist = h("span", {cls: "cn-twist", style: "margin-left:" + row.depth * 18 + "px"},
                    entry ? [] : [icon(closed[row.key] ? "right" : "down", 14)]);
                if (!entry) {
                    twist.addEventListener("click", function () {
                        closed[row.key] = !closed[row.key];
                        build();
                    });
                }
                return h("div", {cls: "cn-tr", style: "height:30px;gap:8px", title: entry ? entry.location + "/" +
                    entry.name + "\n" + entry.rule : label}, [twist, checkbox(state, label, function () {
                    entries.forEach(function (e) {
                        picked[e.id] = state !== true;
                    });
                    list.draw();
                    update();
                }), h("span", {cls: "cn-grow cn-el" + (entry ? "" : " cn-b"), text: label}),
                    entry ? h("span", {cls: "cn-el cn-dim", style: "width:26%;flex:none", text: entry.location}) : null,
                    entry ? h("span", {style: "width:80px;flex:none;text-align:right", text: entry.size === null ?
                        "" : size(entry.size)}) : null,
                    entry ? h("span", {cls: "cn-el cn-dim", style: "width:120px;flex:none",
                        text: entry.action_label}) : null]);
            }, {cls: "cn-panel cn-list", tabindex: "0", "aria-label": "Files found"});
            var build = function () {
                rows = [];
                data.groups.forEach(function (level) {
                    var key = "L" + level.level;
                    rows.push({group: level, depth: 0, key: key});
                    if (!closed[key]) {
                        level.categories.forEach(function (category) {
                            var sub = key + category.key;
                            rows.push({group: category, depth: 1, key: sub});
                            if (!closed[sub]) {
                                category.entries.forEach(function (entry) {
                                    rows.push({entry: entry, depth: 2});
                                });
                            }
                        });
                    }
                });
                list.set(rows.length);
            };
            var notes = [].concat(data.partial ? ["Partial report: " + data.partial_reason] : [], data.warnings,
                data.notes, data.errors.map(function (e) {
                    return e.name + ": " + e.message;
                }));
            sheet = this.cnSheet({title: "Clean", width: 880, height: 640, body: [
                notes.length ? h("div", {cls: "cn-note cn-wrap", style: "max-height:60px;overflow:auto;flex:none",
                    text: notes.join("\n")}) : null,
                all.length ? list.el : h("div", {cls: "cn-empty", text: "Nothing useless was found."}), summary,
                h("div", {cls: "cn-row", style: "flex-wrap:wrap"}, [modes, word]),
                h("div", {cls: "cn-note", text: "Files moved to the quarantine can be restored from Operation " +
                    "History. Deleted files cannot."})],
                buttons: [{label: "Close"}, {label: "Clean", primary: true, action: function () {
                    var params = {id: data.id, entries: chosen().map(function (e) {
                        return e.id;
                    }), action: action, confirm: word.value};
                    me.cnRunSheet("Cleaning…", "cleanup_run", params, function (last) {
                        this.cnReport(last, action === "delete" ? "Deleted files cannot be restored." :
                            "Files were moved to quarantine. Restore them from Operation History.");
                    });
                }}]});
            build();
            list.draw();
            update();
        },

        cnReport: function (last, hint) {
            if (last) {
                this.cnSheet({title: "Report", width: 560, body: [
                    h("div", {cls: "cn-b cn-wrap" + (last.ok ? "" : " cn-bad"), text: last.message}),
                    last.details && last.details.length ? h("div", {cls: "cn-panel cn-wrap", style: "padding:10px",
                        text: last.details.join("\n")}) : null,
                    h("div", {cls: "cn-note", text: hint})], buttons: [{label: "Close", primary: true}]});
            }
        },

        cnQuarantine: function () {
            var me = this;
            var lines = h("div", {cls: "cn-panel cn-fill"}, [h("div", {cls: "cn-line"}, [h("span", {cls: "cn-spin"}),
                "Looking for quarantined files…"])]);
            var roots = [];
            var picked = {};
            var sheet;
            var word = h("input", {cls: "cn-input", type: "text", placeholder: "Type DELETE to confirm",
                "aria-label": "Type DELETE to confirm", oninput: function () {
                    update();
                }});
            var chosen = function () {
                return roots.filter(function (r) {
                    return picked[r.root];
                }).map(function (r) {
                    return r.root;
                });
            };
            var update = function () {
                sheet.buttons[1].disabled = !chosen().length || word.value !== "DELETE" || !!me.cnJobState;
            };
            var draw = function () {
                empty(lines);
                roots.forEach(function (r) {
                    lines.appendChild(h("div", {cls: "cn-line"}, [checkbox(!!picked[r.root], r.root, function () {
                        picked[r.root] = !picked[r.root];
                        draw();
                    }), h("span", {cls: "cn-grow cn-el", title: r.root, text: r.root}),
                        h("span", {cls: "cn-dim", text: plural(r.files, "file") + " · " + size(r.size)})]));
                });
                if (!roots.length) {
                    lines.appendChild(h("div", {cls: "cn-line cn-dim", text: "The quarantine is empty."}));
                }
                update();
            };
            sheet = this.cnSheet({title: "Empty Quarantine", width: 640, height: 420, body: [
                h("div", {cls: "cn-note", text: "Files that Clean moved to quarantine, per folder. Emptying the " +
                    "quarantine deletes them permanently: this cannot be undone."}), lines, word],
                buttons: [{label: "Close"}, {label: "Empty Quarantine", danger: true, disabled: true,
                    action: function () {
                        me.cnRunSheet("Deleting…", "quarantine_empty", {roots: chosen(), confirm: word.value},
                            function (last) {
                                this.cnReport(last, "Deleted files cannot be restored.");
                            });
                    }}]});
            this.cnApi("quarantine", {}, function (data) {
                roots = data.roots;
                roots.forEach(function (r) {
                    picked[r.root] = true;
                });
                draw();
            });
        }
    };
})());
