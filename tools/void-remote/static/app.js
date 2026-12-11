"use strict";
/* Void Remote phone interface. Vanilla JS. Server text is only ever put in with textContent. */
(function () {
  var MODEL_EXT = [".stl", ".step", ".stp", ".obj", ".3mf", ".zip"];
  var MAX_BYTES = 512 * 1024 * 1024;
  var NS = "http://www.w3.org/2000/svg";

  var state = {
    tab: "jobs", jobView: null, jobs: [], printers: null, options: {}, files: [],
    printerId: null, processId: null, filamentId: null, colour: "", colourTouched: false,
    s: { supports: false, infill: 15, walls: 2, brim: false, copies: 1, orient: false },
    uploading: false, progress: 0,
    pc: { roots: null, root: null, path: "", entries: null, filter: "", selected: {}, loading: false },
  };
  var poll = null;
  var $ = function (id) { return document.getElementById(id); };

  /* ---------- tiny DOM helper ---------- */
  function h(tag, attrs) {
    var el = document.createElement(tag);
    if (attrs) for (var k in attrs) {
      var v = attrs[k];
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k.slice(0, 2) === "on") el.addEventListener(k.slice(2), v);
      else if (k === "style") for (var s in v) el.style[s] = v[s];
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (var i = 2; i < arguments.length; i++) add(el, arguments[i]);
    return el;
  }
  function add(el, c) {
    if (c === null || c === undefined || c === false) return;
    if (Array.isArray(c)) { c.forEach(function (x) { add(el, x); }); return; }
    el.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
  }
  function svg(path, size, stroke) {
    var s = document.createElementNS(NS, "svg");
    s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("aria-hidden", "true");
    if (size) { s.setAttribute("width", size); s.setAttribute("height", size); }
    var p = document.createElementNS(NS, "path");
    p.setAttribute("d", path); p.setAttribute("fill", "none"); p.setAttribute("stroke", "currentColor");
    p.setAttribute("stroke-width", stroke || "1.7"); p.setAttribute("stroke-linejoin", "round"); p.setAttribute("stroke-linecap", "round");
    s.appendChild(p); return s;
  }
  var ICON_CUBE = "M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9";
  var ICON_FOLDER = "M3.5 7.5a2 2 0 0 1 2-2h4l2 2.5h7a2 2 0 0 1 2 2v7.5a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z";
  var ICON_PRINTER = "M4 9h16v8H4zM7 9V4h10v5M7 14h10v6H7z";

  /* ---------- formatting ---------- */
  function fmtSize(n) {
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(0) + " KB";
    if (n < 1073741824) return (n / 1048576).toFixed(1) + " MB";
    return (n / 1073741824).toFixed(2) + " GB";
  }
  function fmtTime(sec) {
    if (sec === null || sec === undefined) return "";
    var m = Math.round(sec / 60);
    if (m < 1) return "under 1 min";
    if (m < 60) return m + " min";
    var hh = Math.floor(m / 60), mm = m % 60;
    return hh + " h" + (mm ? " " + mm + " min" : "");
  }
  function ago(ts) {
    var d = Math.max(0, Date.now() / 1000 - ts);
    if (d < 60) return "just now";
    if (d < 3600) return Math.floor(d / 60) + " min ago";
    if (d < 86400) return Math.floor(d / 3600) + " h ago";
    return new Date(ts * 1000).toLocaleDateString();
  }
  function ext(name) { var i = name.lastIndexOf("."); return i < 0 ? "" : name.slice(i).toLowerCase(); }

  /* ---------- api ---------- */
  function api(method, path, body) {
    var opts = { method: method, credentials: "same-origin", headers: { "X-Void-Remote": "1" } };
    if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    return fetch(path, opts).then(function (r) {
      return r.text().then(function (t) {
        var data = null; try { data = t ? JSON.parse(t) : null; } catch (e) { /* not json */ }
        if (r.status === 401 && path !== "/api/pair") { showPair(); }
        if (!r.ok) { var err = new Error((data && data.error) || "Something went wrong."); err.status = r.status; throw err; }
        return data;
      });
    }, function () { throw new Error("Cannot reach the PC. Is Void Remote still running?"); });
  }
  function toast(msg) {
    var t = $("toast"); t.textContent = msg; t.classList.add("show");
    clearTimeout(toast.t); toast.t = setTimeout(function () { t.classList.remove("show"); }, 3200);
  }

  /* ---------- sheets ---------- */
  function sheet(content) {
    var root = $("sheet-root"); root.textContent = "";
    var close = function () { root.textContent = ""; };
    var scrim = h("div", { class: "scrim", onclick: function (e) { if (e.target === scrim) close(); } }, h("div", { class: "sheet", role: "dialog", "aria-modal": "true" }, content(close)));
    root.appendChild(scrim);
    return close;
  }
  function confirmSheet(title, body, label) {
    return new Promise(function (resolve) {
      sheet(function (close) {
        return [h("h2", { text: title }), h("p", { class: "muted", text: body }),
          h("div", { class: "actions" },
            h("button", { class: "btn danger block", type: "button", text: label, onclick: function () { close(); resolve(true); } }),
            h("button", { class: "btn block", type: "button", text: "Cancel", onclick: function () { close(); resolve(false); } }))];
      });
    });
  }

  /* ---------- pairing and boot ---------- */
  function showPair() {
    stopPoll(); $("app").hidden = true; $("pair").hidden = false;
    setTimeout(function () { $("pin").focus(); }, 50);
  }
  function submitPair(ev) {
    if (ev) ev.preventDefault();
    var pin = $("pin").value.replace(/\D/g, "");
    if (pin.length !== 6) { $("pair-msg").textContent = "Enter all 6 digits."; return; }
    $("pair-msg").textContent = "";
    api("POST", "/api/pair", { pin: pin }).then(function () { $("pin").value = ""; boot(); }, function (e) {
      $("pair-msg").textContent = e.message; $("pin").value = ""; $("pin").focus();
    });
  }
  function boot() {
    api("GET", "/api/jobs").then(function (jobs) {
      state.jobs = jobs; $("pair").hidden = true; $("app").hidden = false;
      render(); schedulePoll();
      if (!state.printers) loadPrinters();
    }, function (e) { if (e.status !== 401) { $("pair").hidden = true; $("app").hidden = false; render(); toast(e.message); } });
  }
  function loadPrinters() {
    return api("GET", "/api/printers").then(function (list) {
      state.printers = list;
      var saved = null; try { saved = localStorage.getItem("vr.printer"); } catch (e) { /* private mode */ }
      var keep = list.filter(function (p) { return p.id === (state.printerId || saved); })[0];
      if (keep) return selectPrinter(keep.id, true);
      render();
    }, function (e) { toast(e.message); });
  }
  function selectPrinter(id) {
    state.printerId = id;
    try { localStorage.setItem("vr.printer", id); } catch (e) { /* ignore */ }
    var done = function (o) {
      var p = o.processes.filter(function (x) { return x.id === state.processId; })[0] || o.processes.filter(function (x) { return x.default; })[0] || o.processes[0];
      var f = o.filaments.filter(function (x) { return x.id === state.filamentId; })[0] || o.filaments.filter(function (x) { return x.default; })[0] || o.filaments[0];
      state.processId = p ? p.id : null; state.filamentId = f ? f.id : null;
      if (p) applyProcessDefaults(p);
      if (f && !state.colourTouched) state.colour = f.colour || "#80e7bb";
      render();
    };
    if (state.options[id]) { done(state.options[id]); return Promise.resolve(); }
    return api("GET", "/api/printers/" + encodeURIComponent(id) + "/options").then(function (o) { state.options[id] = o; done(o); }, function (e) { toast(e.message); });
  }
  function applyProcessDefaults(p) {
    state.s.infill = p.infill; state.s.walls = p.walls; state.s.supports = p.supports; state.s.brim = p.brim;
  }
  function curOptions() { return state.printerId ? state.options[state.printerId] : null; }

  /* ---------- tabs ---------- */
  function setTab(tab) {
    state.tab = tab; state.jobView = null;
    if (tab === "files" && !state.pc.roots) loadRoots();
    if (tab === "printers" && !state.printers) loadPrinters();
    if (tab === "jobs") refreshJobs();
    render(); window.scrollTo(0, 0);
  }
  function render() {
    var tabs = document.querySelectorAll(".tabbar button");
    for (var i = 0; i < tabs.length; i++) {
      if (tabs[i].dataset.tab === state.tab) tabs[i].setAttribute("aria-current", "page"); else tabs[i].removeAttribute("aria-current");
    }
    var main = $("main"), sticky = $("sticky");
    var keep = window.scrollY;
    main.textContent = ""; sticky.textContent = ""; sticky.hidden = true;
    var title = { jobs: "Jobs", new: "New slice", files: "PC files", printers: "Printers" }[state.tab];
    var back = null;
    if (state.tab === "jobs" && state.jobView) { title = state.jobView.name || "Job"; back = function () { state.jobView = null; render(); }; }
    if (state.tab === "files" && state.pc.root !== null && state.pc.roots) { back = function () { pcUp(); }; title = state.pc.roots[state.pc.root] ? state.pc.roots[state.pc.root].name : "PC files"; }
    $("title").textContent = title;
    var b = $("back"); b.hidden = !back; b.onclick = back;
    if (state.tab === "jobs") (state.jobView ? renderJobDetail(main) : renderJobs(main));
    else if (state.tab === "new") renderNew(main);
    else if (state.tab === "files") renderFiles(main, sticky);
    else renderPrinters(main);
    window.scrollTo(0, keep);
  }

  /* ---------- jobs ---------- */
  function refreshJobs() {
    return api("GET", "/api/jobs").then(function (jobs) {
      state.jobs = jobs;
      if (state.jobView) { var j = jobs.filter(function (x) { return x.id === state.jobView.id; })[0]; state.jobView = j || null; }
      if (state.tab === "jobs" && !isEditing()) render();
      schedulePoll();
    }, function () { /* keep the last list */ });
  }
  function isEditing() { var a = document.activeElement; return a && (a.tagName === "INPUT" || a.tagName === "SELECT"); }
  function active() { return state.jobs.some(function (j) { return j.state === "queued" || j.state === "slicing"; }); }
  function schedulePoll() {
    stopPoll();
    if (document.hidden || !active() || $("app").hidden) return;
    poll = setInterval(refreshJobs, 2000);
  }
  function stopPoll() { if (poll) { clearInterval(poll); poll = null; } }
  document.addEventListener("visibilitychange", function () { if (document.hidden) stopPoll(); else if (!$("app").hidden) refreshJobs(); });

  function chip(job) {
    var text = { queued: "Waiting", slicing: "Slicing…", done: "Done", failed: "Failed" }[job.state] || job.state;
    return h("span", { class: "chip " + job.state, text: text });
  }
  function jobSummary(job) {
    if (job.state === "done" && job.plates && job.plates.length) {
      var t = 0, g = 0; job.plates.forEach(function (p) { t += p.time_s || 0; g += p.weight_g || 0; });
      return fmtTime(t) + " · " + g.toFixed(1) + " g" + (job.plates.length > 1 ? " · " + job.plates.length + " plates" : "");
    }
    if (job.state === "failed") return job.error || "Could not slice.";
    return ago(job.created);
  }
  function renderJobs(main) {
    if (!state.jobs.length) {
      main.appendChild(h("div", { class: "empty" }, h("h2", { text: "No jobs yet" }), h("p", { text: "Add a model on the New tab and slice it here." }),
        h("button", { class: "btn primary", type: "button", text: "New slice", onclick: function () { setTab("new"); } })));
      return;
    }
    state.jobs.forEach(function (job) {
      main.appendChild(h("button", { class: "item", type: "button", onclick: function () { state.jobView = job; render(); window.scrollTo(0, 0); } },
        h("div", { class: "grow" },
          h("div", { class: "t ell", text: job.name }),
          h("div", { class: "s ell", text: job.printer || "" }),
          h("div", { class: "s " + (job.state === "failed" ? "wrap" : "ell"), text: jobSummary(job) })),
        chip(job)));
    });
  }
  function cubeThumb() { return h("div", { class: "thumb" }, svg(ICON_CUBE)); }
  function renderJobDetail(main) {
    var job = state.jobView;
    main.appendChild(h("div", { class: "row", style: { marginBottom: "12px" } }, chip(job), h("span", { class: "muted small", text: ago(job.created) })));
    var info = [job.printer, job.process_name, job.filament_name].filter(Boolean);
    if (info.length) main.appendChild(h("p", { class: "muted small wrap", text: info.join(" · ") }));
    if (job.state === "failed") main.appendChild(h("div", { class: "card" }, h("strong", { class: "wrap", text: job.error || "Could not slice." })));
    if (job.state === "queued" || job.state === "slicing") {
      main.appendChild(h("div", { class: "card" }, h("strong", { text: job.state === "queued" ? "Waiting for the slicer…" : "Slicing…" }), h("p", { class: "muted small", text: "This page updates by itself." })));
    }
    if (job.state === "done") {
      job.plates.forEach(function (p) {
        var thumb = p.thumbnail ? h("div", { class: "thumb" }, h("img", { alt: "Plate " + p.n + " preview", loading: "lazy", src: "/api/jobs/" + job.id + "/plate/" + p.n + ".png" })) : cubeThumb();
        main.appendChild(h("div", { class: "card plate" }, thumb,
          h("div", { class: "grow" },
            h("h3", { text: "Plate " + p.n }),
            h("div", { class: "stat", text: fmtTime(p.time_s) }),
            h("div", { class: "muted small", text: (p.weight_g !== null ? p.weight_g + " g" : "") + (p.length_m ? " · " + p.length_m + " m" : "") }),
            h("a", { class: "small", style: { color: "#80e7bb", display: "inline-block", padding: "10px 0" }, href: "/api/jobs/" + job.id + "/plate/" + p.n + ".gcode", text: "Download G-code" }))));
      });
      main.appendChild(h("div", { class: "actions" },
        h("a", { class: "btn primary block", href: "/api/jobs/" + job.id + "/download", text: "Download sliced file" + (job.download_bytes ? " (" + fmtSize(job.download_bytes) + ")" : "") })));
    }
    main.appendChild(h("div", { class: "actions" },
      h("button", { class: "btn purple block", type: "button", text: "Slice for another printer", onclick: function () { reslicePicker(job); } }),
      h("button", { class: "btn danger block", type: "button", text: "Delete", onclick: function () {
        confirmSheet("Delete this job?", "The sliced files are removed from the PC. This cannot be undone.", "Delete").then(function (yes) {
          if (!yes) return;
          api("DELETE", "/api/jobs/" + job.id).then(function () { state.jobView = null; toast("Deleted"); refreshJobs(); }, function (e) { toast(e.message); });
        });
      } })));
  }
  function reslicePicker(job) {
    var go = function () { return state.printers ? Promise.resolve() : loadPrinters(); };
    go().then(function () {
      sheet(function (close) {
        var list = (state.printers || []).map(function (p) {
          return h("button", { class: "item", type: "button", onclick: function () {
            close();
            api("POST", "/api/jobs/" + job.id + "/reslice", { printer: p.id }).then(function (nj) {
              state.jobs.unshift(nj); state.jobView = nj; render(); schedulePoll(); toast("Slicing for " + p.name);
            }, function (e) { toast(e.message); });
          } }, h("div", { class: "grow" }, h("div", { class: "t wrap", text: p.name }), h("div", { class: "s", text: p.bed.join(" × ") + " mm" })));
        });
        return [h("h2", { text: "Slice for another printer" }), h("p", { class: "muted small", text: "Uses the same files with the printer's default quality and filament." }), list,
          h("button", { class: "btn block", type: "button", text: "Cancel", onclick: close })];
      });
    });
  }

  /* ---------- new slice ---------- */
  function totalBytes() { return state.files.reduce(function (n, f) { return n + (f.size || 0); }, 0); }
  function loneProject() { return state.files.length === 1 && ext(state.files[0].name) === ".3mf"; }
  function hasPcFiles() { return state.files.some(function (f) { return f.kind === "pc"; }); }
  function addPhoneFiles(list) {
    var rejected = 0;
    for (var i = 0; i < list.length; i++) {
      var f = list[i];
      if (MODEL_EXT.indexOf(ext(f.name)) < 0) { rejected++; continue; }
      state.files.push({ kind: "phone", file: f, name: f.name, size: f.size });
    }
    if (rejected) toast(rejected + " file" + (rejected > 1 ? "s were" : " was") + " skipped. Use STL, STEP, OBJ, 3MF or ZIP.");
    render();
  }
  function stepper(value, min, max, onchange, label) {
    return h("div", { class: "step" },
      h("button", { type: "button", "aria-label": "Less " + label, text: "−", onclick: function () { if (value > min) onchange(value - 1); } }),
      h("output", { text: String(value), "aria-label": label }),
      h("button", { type: "button", "aria-label": "More " + label, text: "+", onclick: function () { if (value < max) onchange(value + 1); } }));
  }
  function toggle(on, onchange, label) {
    return h("button", { class: "switch", type: "button", role: "switch", "aria-checked": on ? "true" : "false", "aria-label": label, onclick: function () { onchange(!on); } });
  }
  function settingRow(label, control) { return h("div", { class: "setting" }, h("div", { class: "lab", text: label }), control); }
  function pickItem(title, sub, on, fn) {
    return h("button", { class: "item pick", type: "button", role: "radio", "aria-checked": on ? "true" : "false", onclick: fn },
      h("span", { class: "dot" }), h("div", { class: "grow" }, h("div", { class: "t wrap", text: title }), h("div", { class: "s", text: sub })));
  }

  function renderNew(main) {
    var input = h("input", { type: "file", multiple: true, accept: ".stl,.step,.stp,.obj,.3mf,.zip", hidden: true, onchange: function () { addPhoneFiles(input.files); input.value = ""; } });
    var drop = h("label", { class: "drop", tabindex: "0" }, svg(ICON_CUBE, 34, "1.8"), h("strong", { text: "Add files" }), h("span", { class: "muted small", text: "STL, STEP, OBJ, 3MF or a ZIP. Tap to choose, or drop here." }), input);
    ["dragenter", "dragover"].forEach(function (n) { drop.addEventListener(n, function (e) { e.preventDefault(); drop.classList.add("over"); }); });
    ["dragleave", "drop"].forEach(function (n) { drop.addEventListener(n, function (e) { e.preventDefault(); drop.classList.remove("over"); }); });
    drop.addEventListener("drop", function (e) { if (e.dataTransfer) addPhoneFiles(e.dataTransfer.files); });
    main.appendChild(drop);

    state.files.forEach(function (f, i) {
      main.appendChild(h("div", { class: "filerow" },
        h("div", { class: "grow" }, h("div", { class: "ell", text: f.name }), h("div", { class: "muted small", text: fmtSize(f.size) })),
        f.kind === "pc" ? h("span", { class: "chip pc", text: "from PC" }) : null,
        h("button", { class: "x", type: "button", "aria-label": "Remove " + f.name, text: "×", onclick: function () { state.files.splice(i, 1); render(); } })));
    });
    if (state.files.length) {
      var big = totalBytes() > MAX_BYTES;
      main.appendChild(h("p", { class: "small " + (big ? "" : "muted"), style: big ? { color: "#ff8696" } : {}, text: state.files.length + (state.files.length === 1 ? " file · " : " files · ") + fmtSize(totalBytes()) + (big ? " — over the 512 MB limit" : "") }));
    }
    main.appendChild(h("button", { class: "btn block", type: "button", text: "Pick files on the PC", onclick: function () { setTab("files"); } }));

    main.appendChild(h("div", { class: "section", text: "Printer" }));
    if (!state.printers) main.appendChild(h("p", { class: "muted", text: "Loading printers…" }));
    else {
      if (loneProject()) {
        main.appendChild(pickItem("Use the settings saved in the project", "Keeps the printer, quality and filament from the 3MF.", !state.printerId, function () { state.printerId = null; render(); }));
      }
      /* Your own presets first, then one card per printer model with its nozzle sizes as chips. */
      state.printers.filter(function (p) { return p.user; }).forEach(function (p) {
        main.appendChild(pickItem(p.name, p.bed.join(" × ") + " mm · your preset", state.printerId === p.id, function () { selectPrinter(p.id); }));
      });
      var groups = [], byModel = {};
      state.printers.filter(function (p) { return !p.user; }).forEach(function (p) {
        if (!byModel[p.model]) { byModel[p.model] = { model: p.model, list: [] }; groups.push(byModel[p.model]); }
        byModel[p.model].list.push(p);
      });
      groups.forEach(function (g) {
        var chosen = g.list.filter(function (p) { return p.id === state.printerId; })[0];
        var first = g.list.filter(function (p) { return p.nozzle === "0.4"; })[0] || g.list[0];
        main.appendChild(pickItem(g.model, first.bed.join(" × ") + " mm", !!chosen, function () { if (!chosen) selectPrinter(first.id); }));
        if (chosen && g.list.length > 1) {
          var row = h("div", { class: "nozzles", role: "radiogroup", "aria-label": "Nozzle size" });
          g.list.forEach(function (p) {
            row.appendChild(h("button", { class: "nozzle", type: "button", role: "radio", "aria-checked": p.id === state.printerId ? "true" : "false", text: (p.nozzle || "?") + " mm", onclick: function () { selectPrinter(p.id); } }));
          });
          main.appendChild(row);
        }
      });
    }

    var o = curOptions();
    var usingProject = loneProject() && !state.printerId;
    if (o && !usingProject) {
      main.appendChild(h("div", { class: "section", text: "Quality" }));
      var q = h("select", { "aria-label": "Quality", onchange: function () {
        state.processId = q.value; var p = o.processes.filter(function (x) { return x.id === q.value; })[0]; if (p) applyProcessDefaults(p); render();
      } }, o.processes.map(function (p) { return h("option", { value: p.id, selected: p.id === state.processId, text: p.name }); }));
      main.appendChild(q);

      main.appendChild(h("div", { class: "section", text: "Filament" }));
      var cur = o.filaments.filter(function (x) { return x.id === state.filamentId; })[0];
      var fsel = h("select", { "aria-label": "Filament", onchange: function () {
        state.filamentId = fsel.value; var f = o.filaments.filter(function (x) { return x.id === fsel.value; })[0];
        if (f && !state.colourTouched) state.colour = f.colour || "#80e7bb"; render();
      } }, o.filaments.map(function (f) { return h("option", { value: f.id, selected: f.id === state.filamentId, text: f.name }); }));
      var colourInput = h("input", { type: "color", value: state.colour || "#80e7bb", "aria-label": "Filament colour", oninput: function () { state.colour = colourInput.value; state.colourTouched = true; sw.style.background = colourInput.value; } });
      var sw = h("label", { class: "swatch", style: { background: state.colour || "#80e7bb" } }, colourInput);
      main.appendChild(h("div", { class: "row" }, h("div", { class: "grow" }, fsel), sw));
      if (cur && cur.type) main.appendChild(h("p", { class: "muted small", text: "Material: " + cur.type }));

      main.appendChild(h("div", { class: "section", text: "Quick settings" }));
      var card = h("div", { class: "card" });
      card.appendChild(settingRow("Supports", toggle(state.s.supports, function (v) { state.s.supports = v; render(); }, "Supports")));
      var rng = h("input", { type: "range", min: "0", max: "100", step: "5", value: String(state.s.infill), "aria-label": "Infill percent" });
      var rv = h("div", { class: "val", text: state.s.infill + "%" });
      rng.addEventListener("input", function () { state.s.infill = parseInt(rng.value, 10); rv.textContent = state.s.infill + "%"; });
      card.appendChild(h("div", { class: "setting" }, h("div", { class: "lab", text: "Infill" }), rv));
      card.appendChild(h("div", { style: { padding: "0 0 6px" } }, rng));
      card.appendChild(settingRow("Walls", stepper(state.s.walls, 1, 20, function (v) { state.s.walls = v; render(); }, "walls")));
      card.appendChild(settingRow("Brim", toggle(state.s.brim, function (v) { state.s.brim = v; render(); }, "Brim")));
      card.appendChild(settingRow("Copies", stepper(state.s.copies, 1, 50, function (v) { state.s.copies = v; render(); }, "copies")));
      card.appendChild(settingRow("Auto-orient", toggle(state.s.orient, function (v) { state.s.orient = v; render(); }, "Auto-orient")));
      main.appendChild(card);
    }

    var ready = state.files.length > 0 && totalBytes() <= MAX_BYTES && !state.uploading && (usingProject || (state.printerId && state.processId && state.filamentId));
    var slice = h("button", { class: "btn primary block", type: "button", text: state.uploading ? "Sending… " + state.progress + "%" : "Slice", disabled: !ready, onclick: function () { sendJob(); } });
    var toPc = h("button", { class: "btn block", type: "button", text: "Just send to PC", disabled: !state.files.length || state.uploading || hasPcFiles() || totalBytes() > MAX_BYTES, onclick: function () { sendInbox(); } });
    var bar = h("div", { class: "progress", hidden: !state.uploading }, h("div", { style: { width: state.progress + "%" } }));
    main.appendChild(h("div", { class: "actions" }, slice, toPc, bar,
      hasPcFiles() ? h("p", { class: "muted small", text: "Files from the PC are already there, so they cannot be sent to the inbox." }) : null));
  }

  function buildForm(withSettings) {
    var fd = new FormData(); var pc = [];
    state.files.forEach(function (f) { if (f.kind === "phone") fd.append("files", f.file, f.name); else pc.push({ root: f.root, path: f.path }); });
    if (withSettings) {
      var usingProject = loneProject() && !state.printerId;
      var settings = usingProject ? {} : {
        printer: state.printerId, process: state.processId, filament: state.filamentId, colour: state.colour || "",
        overrides: { enable_support: state.s.supports, sparse_infill_density: state.s.infill + "%", wall_loops: state.s.walls, brim_type: state.s.brim ? "auto_brim" : "no_brim" },
        arrange: true, orient: state.s.orient, copies: state.s.copies,
      };
      fd.append("settings", JSON.stringify(settings));
      fd.append("pc_files", JSON.stringify(pc));
    }
    return fd;
  }
  function upload(path, fd) {
    return new Promise(function (resolve, reject) {
      var x = new XMLHttpRequest();
      state.uploading = true; state.progress = 0; render();
      x.open("POST", path); x.setRequestHeader("X-Void-Remote", "1"); x.withCredentials = true;
      x.upload.onprogress = function (e) {
        if (!e.lengthComputable) return;
        state.progress = Math.min(100, Math.round(100 * e.loaded / e.total));
        var bar = document.querySelector(".progress > div"), btn = document.querySelector(".actions .btn.primary");
        if (bar) bar.style.width = state.progress + "%"; if (btn) btn.textContent = "Sending… " + state.progress + "%";
      };
      x.onload = function () {
        state.uploading = false;
        var data = null; try { data = JSON.parse(x.responseText); } catch (e) { /* ignore */ }
        if (x.status === 401) { showPair(); reject(new Error("Pair this phone first.")); return; }
        if (x.status >= 200 && x.status < 300) resolve(data); else reject(new Error((data && data.error) || "The upload failed."));
      };
      x.onerror = function () { state.uploading = false; reject(new Error("Cannot reach the PC. Is Void Remote still running?")); };
      x.send(fd);
    });
  }
  function sendJob() {
    upload("/api/jobs", buildForm(true)).then(function (job) {
      state.files = []; state.jobs.unshift(job); state.jobView = job; state.tab = "jobs"; render(); schedulePoll(); window.scrollTo(0, 0);
    }, function (e) { render(); toast("Could not slice: " + e.message); });
  }
  function sendInbox() {
    upload("/api/inbox", buildForm(false)).then(function (r) {
      state.files = []; state.pc.roots = null; render(); toast("Sent " + r.saved.length + (r.saved.length === 1 ? " file" : " files") + " to the PC inbox");
    }, function (e) { render(); toast("Could not send: " + e.message); });
  }

  /* ---------- PC files ---------- */
  function loadRoots() {
    api("GET", "/api/files/roots").then(function (r) { state.pc.roots = r; if (state.tab === "files") render(); }, function (e) { toast(e.message); });
  }
  function loadDir(root, path) {
    state.pc.root = root; state.pc.path = path; state.pc.entries = null; state.pc.filter = ""; state.pc.loading = true; render();
    api("GET", "/api/files/list?root=" + encodeURIComponent(root) + "&path=" + encodeURIComponent(path)).then(function (r) {
      state.pc.entries = r; state.pc.loading = false; state.pc.path = r.path; if (state.tab === "files") render();
    }, function (e) { state.pc.loading = false; toast(e.message); state.pc.root = null; render(); });
  }
  function pcUp() {
    if (state.pc.path) { var parts = state.pc.path.split("/"); parts.pop(); loadDir(state.pc.root, parts.join("/")); }
    else { state.pc.root = null; state.pc.entries = null; render(); }
  }
  function joinPath(a, b) { return a ? a + "/" + b : b; }
  function keyOf(root, path) { return root + ":" + path; }
  function pcCount() { return Object.keys(state.pc.selected).length; }

  function renderFiles(main, sticky) {
    var pc = state.pc;
    if (!pc.roots) { main.appendChild(h("p", { class: "muted", text: "Loading…" })); return; }
    if (pc.root === null) {
      main.appendChild(h("p", { class: "muted small", text: "Pick model files stored on this PC to slice them." }));
      if (!pc.roots.length) main.appendChild(h("div", { class: "empty" }, h("p", { text: "No folders are shared from the PC." })));
      pc.roots.forEach(function (r) {
        main.appendChild(h("button", { class: "item", type: "button", onclick: function () { loadDir(r.id, ""); } },
          h("span", { class: "glyph" }, svg(ICON_FOLDER, 34)), h("div", { class: "grow" }, h("div", { class: "t", text: r.name }), r.inbox ? h("div", { class: "s", text: "Files sent from this phone" }) : null)));
      });
      renderPcBar(sticky);
      return;
    }
    var root = pc.roots[pc.root];
    var crumbs = h("div", { class: "crumbs" }, h("button", { type: "button", text: "All folders", onclick: function () { pc.root = null; pc.entries = null; render(); } }));
    crumbs.appendChild(h("span", { text: "›" }));
    var acc = "";
    crumbs.appendChild(h("button", { type: "button", text: root.name, onclick: function () { loadDir(pc.root, ""); } }));
    if (pc.path) pc.path.split("/").forEach(function (seg) {
      acc = joinPath(acc, seg); var at = acc;
      crumbs.appendChild(h("span", { text: "›" })); crumbs.appendChild(h("button", { type: "button", text: seg, onclick: function () { loadDir(pc.root, at); } }));
    });
    main.appendChild(crumbs);
    var filter = h("input", { class: "field", type: "search", placeholder: "Filter by name", value: pc.filter, "aria-label": "Filter by name", autocomplete: "off", autocapitalize: "off" });
    var list = h("div");
    filter.addEventListener("input", function () { pc.filter = filter.value; fillList(); });
    main.appendChild(filter); main.appendChild(h("div", { style: { height: "12px" } })); main.appendChild(list);
    function fillList() {
      list.textContent = "";
      if (pc.loading || !pc.entries) { list.appendChild(h("p", { class: "muted", text: "Loading…" })); return; }
      var q = pc.filter.trim().toLowerCase();
      var rows = pc.entries.entries.filter(function (e) { return !q || e.name.toLowerCase().indexOf(q) >= 0; });
      if (!rows.length) list.appendChild(h("div", { class: "empty" }, h("p", { text: q ? "Nothing matches that name." : "No folders or model files here." })));
      rows.forEach(function (e) {
        var p = joinPath(pc.path, e.name);
        if (e.kind === "dir") {
          list.appendChild(h("button", { class: "item", type: "button", onclick: function () { loadDir(pc.root, p); } },
            h("span", { class: "glyph" }, svg(ICON_FOLDER, 34)), h("div", { class: "grow t ell", text: e.name })));
          return;
        }
        var k = keyOf(pc.root, p), on = !!pc.selected[k];
        var rowBtn = h("button", { class: "item pick", type: "button", role: "checkbox", "aria-checked": on ? "true" : "false", onclick: function () {
          if (pc.selected[k]) delete pc.selected[k]; else pc.selected[k] = { kind: "pc", root: pc.root, path: p, name: e.name, size: e.size };
          fillList(); renderPcBar($("sticky"));
        } }, h("span", { class: "box" }), h("div", { class: "grow" }, h("div", { class: "t wrap", text: e.name }), h("div", { class: "s", text: fmtSize(e.size) + " · " + new Date(e.modified * 1000).toLocaleDateString() })));
        var row = h("div", { class: "row" }, h("div", { class: "grow" }, rowBtn));
        if (root.inbox) {
          row.appendChild(h("button", { class: "x", type: "button", "aria-label": "Delete " + e.name, style: { marginTop: "-10px" }, onclick: function () {
            confirmSheet("Delete from the inbox?", e.name + " will be removed from the PC. This cannot be undone.", "Delete").then(function (yes) {
              if (!yes) return;
              api("DELETE", "/api/inbox/" + encodeURIComponent(e.name)).then(function () { delete pc.selected[k]; toast("Deleted"); loadDir(pc.root, pc.path); }, function (err) { toast(err.message); });
            });
          } }, svg("M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12", 22, "1.8")));
        }
        list.appendChild(row);
      });
      if (pc.entries.truncated) list.appendChild(h("p", { class: "muted small", text: "Only the first 2000 items are shown. Use the filter." }));
    }
    fillList(); renderPcBar(sticky);
    main.appendChild(h("div", { style: { height: "76px" }, "aria-hidden": "true" }));
  }
  function renderPcBar(sticky) {
    sticky.textContent = "";
    var n = pcCount();
    if (!n) { sticky.hidden = true; return; }
    sticky.hidden = false;
    sticky.appendChild(h("button", { class: "btn primary", type: "button", text: "Add " + n + " to job", onclick: function () {
      var added = 0;
      Object.keys(state.pc.selected).forEach(function (k) {
        var f = state.pc.selected[k];
        if (!state.files.some(function (x) { return x.kind === "pc" && x.root === f.root && x.path === f.path; })) { state.files.push(f); added++; }
      });
      state.pc.selected = {}; toast(added + (added === 1 ? " file" : " files") + " added"); setTab("new");
    } }));
  }

  /* ---------- printers ---------- */
  function renderPrinters(main) {
    if (!state.printers) { main.appendChild(h("p", { class: "muted", text: "Loading…" })); return; }
    if (!state.printers.length) { main.appendChild(h("div", { class: "empty" }, h("h2", { text: "No printers found" }), h("p", { text: "Add a printer in Void Slicer on the PC." }))); return; }
    state.printers.forEach(function (p) {
      main.appendChild(h("div", { class: "item" }, h("span", { class: "glyph" }, svg(ICON_PRINTER, 34)),
        h("div", { class: "grow" }, h("div", { class: "t wrap", text: p.name }),
          h("div", { class: "s", text: (p.nozzle ? p.nozzle + " mm nozzle · " : "") + p.bed.join(" × ") + " mm" + (p.user ? " · your preset" : "") }))));
    });
    main.appendChild(h("p", { class: "muted small", text: "Printers come from Void Slicer on the PC. This list is read-only." }));
  }

  /* ---------- wire up ---------- */
  var tabButtons = document.querySelectorAll(".tabbar button");
  for (var i = 0; i < tabButtons.length; i++) tabButtons[i].addEventListener("click", function (e) { setTab(e.currentTarget.dataset.tab); });
  $("pair-form").addEventListener("submit", submitPair);
  $("pin").addEventListener("input", function () { var v = $("pin").value.replace(/\D/g, "").slice(0, 6); $("pin").value = v; if (v.length === 6) submitPair(); });
  window.addEventListener("pageshow", function (e) { if (e.persisted && !$("app").hidden) refreshJobs(); });
  boot();
})();
