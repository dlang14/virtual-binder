(function () {
  "use strict";
  var D = window.BINDER_DATA;
  if (!D) {
    // No generated data yet (fresh clone): explain how to build it instead of showing a broken page.
    document.getElementById("homeView").innerHTML = '<div class="empty-msg"><h2>Run the build first</h2>' +
      "<p>This page reads <code>binder-data.js</code>, which is generated from your PriceCharting collection export and isn't included in the repo.</p>" +
      "<ol><li>Export your collection from PriceCharting as a CSV and save it as <code>data/collection.csv</code>.</li>" +
      "<li>Run <code>python3 scripts/build.py</code> (on Windows: <code>py scripts\\build.py</code>). To try it with the example data instead, run <code>python3 scripts/build.py data/sample-collection.csv</code>.</li>" +
      "<li>Reload this page.</li></ol>" +
      "<p>Or run <code>python3 scripts/serve.py</code> and open <code>http://127.0.0.1:8123</code>: it builds the page and lets you add your first cards.</p></div>";
    return;
  }

  var $ = function (id) { return document.getElementById(id); };
  var money = function (c) { return "$" + (c / 100).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); };
  var esc = function (s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (ch) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]; }); };
  var numKey = function (n) { var m = /^([A-Za-z]*)(\d+)/.exec(String(n || "")); return m ? [m[1].toUpperCase(), +m[2]] : ["~", 1e9]; };


  // ---- derived from the page data: pockets (one per distinct card + variant + grade) and lookups ----
  // Built at load, and again when setData() brings a rebuilt page. The containers keep their identity, because the
  // feature scripts hold references to them (VB.pockets, VB.pocketByKey, VB.setsByKey, ...).
  var setsByKey = {}, pockets = [], byKey = {}, setPos = {}, byEntryKey = {}, byPcId = {}, un = [], costRows = [], gain = 0;
  function clear(o) { Object.keys(o).forEach(function (k) { delete o[k]; }); }
  function derive() {
    [setsByKey, byKey, setPos, byEntryKey, byPcId].forEach(clear);
    D.sets.forEach(function (s, i) {
      setsByKey[s.key] = s; setPos[s.key] = i;
      s.slotIndex = {}; (s.completeList || []).forEach(function (c, j) { if (!(c.slot in s.slotIndex)) s.slotIndex[c.slot] = j; });
    });
    var map = {}, list = [];
    D.entries.forEach(function (e, i) {
      byEntryKey[e.key] = i; (byPcId[e.pcId] = byPcId[e.pcId] || []).push(i);
      if (!e.match) return;
      var k = e.console + "|" + e.match.id + "|" + (e.variant || "") + "|" + e.grade, p = map[k];
      if (!p) {
        p = map[k] = { key: k, set: e.console, name: e.name, variant: e.variant, number: e.number, grade: e.grade, graded: e.graded,
          images: e.images || [], match: e.match, slot: e.slot, qty: 0, valueCents: 0, rows: [] };
        list.push(p);
      }
      p.qty += e.qty; p.valueCents += e.valueCents; p.rows.push(e);
    });
    list.forEach(function (p) {
      p.unitCents = p.qty ? Math.round(p.valueCents / p.qty) : p.valueCents;
      var s = setsByKey[p.set];
      p.order = s && p.slot in s.slotIndex ? s.slotIndex[p.slot] : 1e6 + numKey(p.number)[1];
      p.hay = [p.name, p.variant, "#" + p.number, p.number, s ? s.name : p.set, p.grade, p.match.apiName].join(" ").toLowerCase();
      p.added = p.rows.reduce(function (a, r) { return (r.dateEntered || "") > a ? r.dateEntered : a; }, "");
      byKey[p.key] = p;
    });
    pockets.length = 0; Array.prototype.push.apply(pockets, list);
    un.length = 0; D.entries.forEach(function (e) { if (!e.match) un.push(e); });
    costRows = D.entries.filter(function (e) { return e.costCents > 0; });
    gain = costRows.reduce(function (a, e) { return a + e.valueCents - e.costCents; }, 0);
  }
  derive();

  // ---- images: card database image first, then PriceCharting's photo, then artwork / a labeled sleeve ----
  // srcs = e.images from build.py ([{img, thumb, source: "db" | "pc"}]). If a URL fails to load, the
  // document-level error handler below moves on to the next source, then to the fallback.
  function imgTag(srcs, opts) {
    opts = opts || {};
    var list = (srcs || []).map(function (x) { return { u: opts.large ? x.img : (x.thumb || x.img), s: x.source }; });
    var fbArt = opts.art ? ' data-fb-art="' + esc(opts.art) + '"' : "";
    var fbHtml = opts.fbHtml ? ' data-fb-html="' + esc(opts.fbHtml) + '"' : "";
    if (!list.length) return opts.art ? '<img class="art owned-art" src="' + esc(opts.art) + '" alt="">' : '<div class="noimg' + (opts.fbHtml ? " ph" : "") + '">' + (opts.fbHtml || "") + "</div>";
    return '<img' + (opts.lazy ? ' loading="lazy"' : "") + ' src="' + esc(list[0].u) + '" alt="' + esc(opts.alt || "") + '" data-srcs="' + esc(JSON.stringify(list)) + '" data-i="0"' + fbArt + fbHtml + ">" +
      '<span class="tag pcmark" title="Photo from PriceCharting (no card-database image)">PC photo</span>';
  }
  // Card-shaped stand-in while a card has no image: name, set and number. A later refresh looks for one.
  function placeholder(name, set, number) {
    return '<span class="ph-tag">No image yet</span><b>' + esc(name) + '</b><span class="ph-set">' + esc(String(set || "").replace(/^Pokemon /, "")) +
      "</span>" + (number ? '<span class="ph-no">#' + esc(number) + "</span>" : "");
  }
  var firstSrc = function (srcs) { return srcs && srcs[0] ? srcs[0].source : null; };
  var pcCls = function (srcs) { return firstSrc(srcs) === "pc" ? " src-pc" : ""; };
  document.addEventListener("error", function (ev) {
    var im = ev.target;
    if (!im || im.tagName !== "IMG" || !im.hasAttribute("data-srcs")) return;
    var list = JSON.parse(im.getAttribute("data-srcs")), i = +im.getAttribute("data-i") + 1;
    var holder = im.closest(".pocket") || im.parentNode;
    if (i < list.length) {
      im.setAttribute("data-i", i); if (holder) holder.classList.toggle("src-pc", list[i].s === "pc"); im.src = list[i].u; return;
    }
    im.removeAttribute("data-srcs"); if (holder) holder.classList.remove("src-pc");
    var art = im.getAttribute("data-fb-art");
    if (art) { im.className = "art owned-art"; im.src = art; return; }
    if (im.id === "zoomImg") { im.style.display = "none"; return; }
    var d = document.createElement("div"); d.className = im.hasAttribute("data-fb-html") ? "noimg ph" : "noimg"; d.innerHTML = im.getAttribute("data-fb-html") || "Image unavailable"; im.replaceWith(d);
  }, true);
  function setZoomImg(srcs, art) {
    var z = $("zoomImg"), list = (srcs || []).map(function (x) { return { u: x.img, s: x.source }; });
    z.removeAttribute("data-srcs"); z.removeAttribute("data-fb-art");
    z.parentNode.classList.toggle("src-pc", firstSrc(srcs) === "pc");
    if (list.length) {
      z.setAttribute("data-srcs", JSON.stringify(list)); z.setAttribute("data-i", "0");
      if (art) z.setAttribute("data-fb-art", art);
      z.src = list[0].u; z.style.display = "";
    } else if (art) { z.src = art; z.style.display = ""; }
    else { z.src = ""; z.style.display = "none"; }
  }

  // ---- sidebar footer ----
  var T = D.totals, PR = D.pricing || {};
  var MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  // D.generated is build.py's local "YYYY-MM-DD HH:MM TZ"; shown as written, not converted to the viewer's zone.
  function builtAt(g) {
    var m = /^(\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d)/.exec(String(g || ""));
    if (!m) return "";
    var h = +m[4];
    return MON[+m[2] - 1] + " " + (+m[3]) + ", " + ((h + 11) % 12 + 1) + ":" + m[5] + " " + (h < 12 ? "AM" : "PM");
  }
  function paintSideFoot() {
    var builtLabel = builtAt(D.generated);
    $("sideFoot").innerHTML = (PR.priced || PR.kept ? "TCGplayer prices via JustTCG" : "PriceCharting prices") + (builtLabel ? "<br>Last build " + builtLabel : "");
  }
  paintSideFoot();

  // ---- binder colors and summaries (Home, Binders, Value and card pages share these) ----
  var PALETTE = ["#2347E8", "#0F7C6E", "#C23B2E", "#9A5B05", "#5B2F9E", "#B0287A", "#C9581E", "#3A3F47", "#5E7F1E", "#1F6FB2"];
  // Sets take palette colors in set order so neighbours differ; other ids (your binders) hash into the palette.
  function colorFor(id) { if (setPos[id] != null) return PALETTE[setPos[id] % PALETTE.length]; var h = 0; String(id).split("").forEach(function (c) { h = (h * 31 + c.charCodeAt(0)) >>> 0; }); return PALETTE[h % PALETTE.length]; }
  var REGION_COLORS = { kanto: "#0F7C6E", johto: "#9A5B05", hoenn: "#C23B2E", sinnoh: "#2F45B5", unova: "#3A3F47", kalos: "#B0287A", alola: "#C9581E", galar: "#5B2F9E", paldea: "#5E7F1E" };
  function coverOf(list) { var best = null; list.forEach(function (p) { if (p.images && p.images.length && (!best || p.unitCents > best.unitCents)) best = p; }); return best ? best.images : null; }
  function setSummary(s) {
    var mine = pockets.filter(function (p) { return p.set === s.key; }), slots = {}, val = 0, qty = 0;
    mine.forEach(function (p) { if (p.slot in s.slotIndex) slots[p.slot] = 1; val += p.valueCents; qty += p.qty; });
    var have = Object.keys(slots).length, total = s.completeList ? s.completeList.length : 0;
    return { id: "set:" + s.key, kind: "set", key: s.key, name: s.name, color: colorFor(s.key), go: "binder/" + s.key, have: have, total: total,
      valueCents: val, cards: qty, pct: total ? have / total : 1, cover: coverOf(mine), added: mine.reduce(function (a, p) { return p.added > a ? p.added : a; }, ""),
      line: total ? have + " of " + total + " · " + money(val) : qty + " card" + (qty === 1 ? "" : "s") + " you own · " + money(val) };
  }
  function allSummary() {
    return { id: "all", kind: "all", name: "All cards", color: "#16181D", go: "binder/all", cards: T.cards, valueCents: T.valueCents, pct: 1, cover: coverOf(pockets),
      line: T.cards.toLocaleString("en-US") + " cards · " + money(T.valueCents) };
  }
  function searchPill(id, ph, val) {
    return '<label class="spill"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/></svg>' +
      '<input type="search" id="' + id + '" placeholder="' + esc(ph) + '" aria-label="' + esc(ph) + '" value="' + esc(val || "") + '" autocomplete="off"></label>';
  }

  // A labelled menu in the same pill; options are [value, label], attrs the <select>'s own attributes.
  function selectPill(label, attrs, options, val) {
    return '<label class="selpill"><span>' + esc(label) + "</span><select " + attrs + ">" + options.map(function (o) {
      return '<option value="' + esc(o[0]) + '"' + (o[0] === val ? " selected" : "") + ">" + esc(o[1]) + "</option>";
    }).join("") + "</select></label>";
  }

  // ---- open binder: two pages side by side (one on phones), rings in the gutter, a pager below ----
  var perSpread = function () { return window.innerWidth < 760 ? 1 : 2; };
  function clampAt(at, n) { var per = perSpread(); at = Math.max(0, Math.min(at || 0, n - 1)); return at - at % per; }
  function chunkPages(cells, size, empty) {
    var out = [];
    for (var i = 0; i < cells.length || !out.length; i += size) { var c = cells.slice(i, i + size); while (c.length < size) c.push(empty); out.push(c); }
    return out;
  }
  function spreadHTML(pages, at, color, cols) {
    var per = perSpread(), n = pages.length, shown = pages.slice(at, at + per), spreads = Math.ceil(n / per), cur = Math.floor(at / per);
    var pg = function (cells, i) { return '<div class="bpage"><div class="bgrid c' + cols + '">' + cells.join("") + '</div><span class="pno' + (i ? " r" : "") + '">' + (at + i + 1) + "</span></div>"; };
    var inner = pg(shown[0], 0) + (per > 1 ? '<div class="rings" aria-hidden="true"><i></i><i></i><i></i></div>' + (shown[1] ? pg(shown[1], 1) : '<div class="bpage blank"></div>') : "");
    var lbl = (shown[1] ? "Pages " + (at + 1) + "–" + (at + 2) : "Page " + (at + 1)) + " of " + n;
    return '<div class="binder3d' + (per > 1 ? "" : " single") + '" style="--bc:' + color + '">' + inner + "</div>" +
      '<div class="pager"><button type="button" class="pgb prev" data-pg="-1" aria-label="Previous pages"' + (cur ? "" : " disabled") + ">‹</button>" +
      '<span class="pgl">' + lbl + '</span><input type="range" class="pgr" min="0" max="' + Math.max(0, spreads - 1) + '" value="' + cur + '" aria-label="Pages"' + (spreads > 1 ? "" : " disabled") +
      ' style="--p:' + (spreads > 1 ? cur / (spreads - 1) * 100 : 0) + '%">' +
      '<button type="button" class="pgb next" data-pg="1" aria-label="Next pages"' + (cur < spreads - 1 ? "" : " disabled") + ">›</button></div>";
  }
  // One pager listener per view: get() is the first page shown, set(at) redraws from that page.
  function bindPager(el, get, set) {
    el.addEventListener("click", function (ev) { var b = ev.target.closest("[data-pg]"); if (b && !b.disabled) set(get() + +b.getAttribute("data-pg") * perSpread()); });
    el.addEventListener("change", function (ev) { if (ev.target.classList.contains("pgr")) set(+ev.target.value * perSpread()); });
    bindSwipe(el);
  }
  var turnHint = function () { return window.matchMedia && window.matchMedia("(hover: none)").matches ? "Swipe to turn pages." : "Use ← and → to turn pages."; };
  // Turns the page the way the pager's ‹ › buttons do; false when there's no page that way.
  function turnPage(scope, dir) {
    var b = scope.querySelector(".pager .pgb." + (dir > 0 ? "next" : "prev"));
    if (!b || b.disabled) return false;
    b.click(); return true;
  }
  // A quick sideways swipe across the binder turns the page. It has to be quick, so a long press that starts dragging
  // a card (My Binders) never counts, and a drag that does start cancels it.
  function bindSwipe(el) {
    var s = null;
    el.addEventListener("touchstart", function (ev) {
      var t = ev.touches[0];
      s = ev.touches.length === 1 && ev.target.closest(".binder3d") ? { x: t.clientX, y: t.clientY, at: Date.now() } : null;
    }, { passive: true });
    el.addEventListener("touchmove", function (ev) { if (ev.touches.length > 1) s = null; }, { passive: true });
    el.addEventListener("touchcancel", function () { s = null; }, { passive: true });
    el.addEventListener("dragstart", function () { s = null; });
    el.addEventListener("touchend", function (ev) {
      if (!s) return;
      var t = ev.changedTouches[0], dx = t.clientX - s.x, dy = t.clientY - s.y, quick = Date.now() - s.at < 600;
      s = null;
      if (quick && Math.abs(dx) >= 50 && Math.abs(dx) > 1.5 * Math.abs(dy)) turnPage(el, dx < 0 ? 1 : -1);
    }, { passive: true });
  }
  // ← and → turn the open binder's pages, unless you're typing, on a chart (it steps through days), or in a popup.
  document.addEventListener("keydown", function (ev) {
    if ((ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
    var t = ev.target;
    if (t && (t.isContentEditable || /^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName) || (t.closest && t.closest("svg.lchart")))) return;
    if (!$("zoom").hidden || document.querySelector(".qa-back, .more-sheet")) return;
    var view = document.querySelector(".content > main:not([hidden])");
    if (view && turnPage(view, ev.key === "ArrowRight" ? 1 : -1)) ev.preventDefault();
  });
  // ---- rendering ----
  // Caption strip under a card: line 1 = name (+variant) and price, line 2 = chips and muted details.
  function capHTML(o) {
    var chips = (o.chips || []).filter(Boolean).join("");
    return '<div class="caption"><div class="l1"><span class="n" title="' + esc(o.title || o.name) + '">' + esc(o.name) +
      (o.variant ? ' <span class="var">· ' + esc(o.variant) + "</span>" : "") + "</span>" +
      (o.price != null ? '<span class="v">' + o.price + "</span>" : "") + "</div>" +
      '<div class="l2">' + chips + (o.pc ? '<span class="chip pcchip" title="Photo from PriceCharting (no card-database image)">PC photo</span>' : "") +
      '<span class="d" title="' + esc(o.line2 || "") + '">' + esc(o.line2 || "") + "</span></div></div>";
  }
  var chip = function (text, cls, title) { return '<span class="chip' + (cls ? " " + cls : "") + '"' + (title ? ' title="' + esc(title) + '"' : "") + ">" + text + "</span>"; };
  var gradeChip = function (e) { return e.graded ? chip(esc(e.grade), "graded") : ""; };

  // ---- price provenance (build.py "Pricing"): which source and condition each price comes from ----
  var WEAR = { NM: "Near Mint", LP: "Lightly Played", MP: "Moderately Played", HP: "Heavily Played", DMG: "Damaged" };
  // Chips for a card's rows: its wear when it isn't Near Mint, and a label when the price isn't a TCGplayer price.
  function priceChips(rows) {
    var wear = {}, fb = 0, sk = 0, none = 0, pend = 0, kept = 0, uv = [], out = [];
    rows.forEach(function (e) {
      var p = e.price || {};
      if (p.cond && p.cond !== "NM") wear[p.cond] = 1;
      if (p.pending && p.state !== "kept") pend++;
      if (p.state === "kept") kept++;
      if (p.unverified) uv.push(p.reason); else if (p.state === "fallback") fb++; else if (p.state === "skipped") sk++; else if (p.state === "none" && !p.pending) none++;
    });
    Object.keys(wear).forEach(function (w) { out.push(chip(esc(w), "wear", "Condition from your notes: " + WEAR[w])); });
    if (uv.length) out.push(chip("unverified", "unverified", uv.join("\n") + ". Showing the last listed TCGplayer price when one is on file, otherwise the PriceCharting price from your export."));
    if (kept) out.push(chip("last listed", "kept", "Last listed JustTCG / TCGplayer price: this refresh didn't get a new quote (empty answer, error, or a failed match)."));
    if (fb) out.push(chip("PC price", "pcprice", "PriceCharting price, not adjusted for condition: no TCGplayer price for this exact condition and printing"));
    if (sk) out.push(chip("PC price", "pcprice", "PriceCharting price: non-English cards aren't priced from TCGplayer"));
    if (pend) out.push(chip("price pending", "pending", "No price yet: the price service couldn't answer (daily or monthly limit, or an outage). A later add or rebuild retries."));
    if (none) out.push(chip("no price", "noprice", "No price available for this card"));
    return out.join("");
  }
  // "Price" lines for the zoom panel, one per row (rows can differ in condition or source).
  function priceDetail(rows) {
    var lines = rows.map(function (e) {
      var p = e.price || {}, pre = rows.length > 1 ? "x" + e.qty + " · " : "";
      if (p.state === "priced") {
        return pre + money(e.unitCents) + " · " + esc(p.src) + " · " + esc(p.cond) + " " + esc(p.printing || "") + (p.asOf ? " · as of " + esc(p.asOf) : "") +
          (p.stale ? " · <b>price not current</b>" : "");
      }
      if (p.state === "kept") {
        return pre + money(e.unitCents) + " · last listed JustTCG / TCGplayer · " + esc(p.cond || "") + " " + esc(p.printing || "") +
          " · a fresh quote wasn't available" + (p.reason ? " · " + esc(p.reason) : "");
      }
      if (p.pending) return pre + "<b>price pending</b> · " + esc(p.reason || "") + " · retried on the next add or rebuild";
      if (p.state === "none") return pre + "<b>no price</b> · " + esc(p.reason || "");
      return pre + money(e.unitCents) + " · <b>PriceCharting</b>, not condition-adjusted · " + esc(p.reason || "");
    });
    return "<dt>Price</dt><dd>" + lines.join("<br>") + "</dd>";
  }
  // ---- set binders: one per set, plus "all" for the whole collection; 4×4 pages, two at a time ----
  var bstate ={ id: null, q: "", sort: "number", missing: true, at: 0, sel: null, jump: false };
  var EMPTY = '<div class="vslot empty"></div>';
  function ownSlot(p) {
    return '<div class="vslot own' + pcCls(p.images) + (bstate.sel === p.key ? " sel" : "") + '" role="button" tabindex="0" data-k="' + esc(p.key) + '" title="' +
      esc(p.name + (p.variant ? " · " + p.variant : "") + " #" + p.number + (p.graded ? " · " + p.grade : "")) + '">' +
      imgTag(p.images, { lazy: true, alt: p.name, fbHtml: placeholder(p.name, setsByKey[p.set] ? setsByKey[p.set].name : p.set, p.number) }) +
      '<span class="vprice">' + money(p.unitCents) + "</span>" + (p.qty > 1 ? '<span class="vqty">×' + p.qty + "</span>" : "") + "</div>";
  }
  function missSlot(c, i) {
    return '<div class="vslot miss" role="button" tabindex="0" data-miss="' + i + '" title="' + esc(c.name + " #" + c.number + " · not in your collection") + '">' +
      (c.thumb ? '<img class="ghost" loading="lazy" src="' + esc(c.thumb) + '" alt="">' : "") +
      '<span class="mno">#' + esc(c.number) + '</span><span class="mnm">' + esc(c.name) + "</span></div>";
  }
  function binderItems(s) {
    var q = bstate.q, all = !s;
    var mine = pockets.filter(function (p) { return (all || p.set === s.key) && (!q || p.hay.indexOf(q) >= 0); });
    var cmp = bstate.sort === "value" ? function (a, b) { return (b.unitCents - a.unitCents) || (a.order - b.order); }
      : bstate.sort === "added" ? function (a, b) { return (a.added < b.added ? 1 : a.added > b.added ? -1 : 0) || (b.unitCents - a.unitCents); }
      : function (a, b) { return (setPos[a.set] - setPos[b.set]) || (a.order - b.order) || (b.unitCents - a.unitCents); };
    mine.sort(cmp);
    var own = function (p) { return { html: ownSlot(p), own: 1, v: p.valueCents, k: p.key }; };
    if (all || !s.completeList || !bstate.missing) return mine.map(own);
    var ownedSlots = {};
    pockets.forEach(function (p) { if (p.set === s.key) ownedSlots[p.slot] = 1; });
    var miss = function (c, i) { return !ownedSlots[c.slot] && (!q || (c.name + " #" + c.number).toLowerCase().indexOf(q) >= 0) ? { html: missSlot(c, i), own: 0, v: 0 } : null; };
    if (bstate.sort !== "number") return mine.map(own).concat(s.completeList.map(miss).filter(Boolean));
    var bySlot = {}, items = [];
    mine.forEach(function (p) { (bySlot[p.slot] = bySlot[p.slot] || []).push(p); });
    s.completeList.forEach(function (c, i) {
      if (bySlot[c.slot]) { bySlot[c.slot].forEach(function (p) { items.push(own(p)); }); delete bySlot[c.slot]; }
      else { var m = miss(c, i); if (m) items.push(m); }
    });
    Object.keys(bySlot).forEach(function (k) { bySlot[k].forEach(function (p) { items.push(own(p)); }); });
    return items;
  }
  var SORTS = [["number", "Card number"], ["value", "Value"], ["added", "Recently added"]];
  function curSet() { return bstate.id === "all" ? null : setsByKey[bstate.id]; }
  function renderBinder() {
    if (bstate.id !== "all" && !setsByKey[bstate.id]) bstate.id = "all";
    var s = curSet(), sum = s ? setSummary(s) : allSummary();
    var ac = !s && window.VB_HOSTED && window.VB && window.VB.binders ? window.VB.binders.allCards() : null;
    $("binder").innerHTML = '<nav class="crumb"><a href="#binders" data-go="binders">Binders</a><span>/</span><b>' + esc(sum.name) + "</b></nav>" +
      '<div class="bhead"><div class="bh-l"><span class="bthumb" style="--bc:' + sum.color + '">' + (sum.cover ? '<img src="' + esc(sum.cover[0].thumb || sum.cover[0].img) + '" alt="">' : "") + "</span>" +
      '<div><h1 class="title">' + esc(sum.name) + (ac && ac.shared ? ' <span class="share-pill">Shared</span>' : "") + '</h1><p class="subl" id="bSub"></p></div></div>' +
      '<div class="bh-r">' +
      (ac ? '<span class="share-ctl"><label class="share-opt"><input type="checkbox" id="bShareAll"' + (ac.shared ? " checked" : "") + '> Share binder</label>' + (ac.shared ? '<label class="share-opt"><input type="checkbox" id="bShareAllPrices"' + (ac.sharePrices ? " checked" : "") + '> Share prices as well?</label>' : "") + "</span>" : "") +
      searchPill("bFind", "Find in binder", bstate.q) +
      selectPill("Sort", 'id="bSort"', SORTS, bstate.sort) +
      (s && s.completeList ? '<button type="button" class="darkpill' + (bstate.missing ? " on" : "") + '" id="bMissing" aria-pressed="' + bstate.missing + '"><span class="ck" aria-hidden="true">✓</span>Show missing</button>' : "") +
      '</div></div><div id="bBody"></div>';
    renderBinderBody();
    $("unmatched").hidden = !(bstate.id === "all" && un.length);
  }
  function renderBinderBody() {
    var s = curSet(), sum = s ? setSummary(s) : allSummary(), items = binderItems(s);
    var pages = chunkPages(items, 16, { html: EMPTY, own: 0, v: 0, empty: 1 }), per = perSpread();
    if (bstate.jump && bstate.sel) {
      var ix = -1; items.forEach(function (x, i) { if (x.k === bstate.sel && ix < 0) ix = i; });
      if (ix >= 0) bstate.at = Math.floor(ix / 16);
    }
    bstate.jump = false; bstate.at = clampAt(bstate.at, pages.length);
    var vis = [].concat.apply([], pages.slice(bstate.at, bstate.at + per)).filter(function (x) { return !x.empty; });
    var vOwn = vis.filter(function (x) { return x.own; }).length, vVal = vis.reduce(function (a, x) { return a + x.v; }, 0);
    $("bSub").textContent = (s && s.completeList ? sum.have + " of " + sum.total + " cards" : sum.cards.toLocaleString("en-US") + " card" + (sum.cards === 1 ? "" : "s")) +
      " · " + money(sum.valueCents) + " · " + pages.length + " page" + (pages.length === 1 ? "" : "s") +
      (bstate.q ? " · " + items.filter(function (x) { return x.own; }).length + " of yours match “" + bstate.q + "”" : "");
    var hasMiss = vis.length > vOwn;
    $("bBody").innerHTML = (items.length ? spreadHTML(pages.map(function (pg) { return pg.map(function (x) { return x.html; }); }), bstate.at, sum.color, 4) +
      '<p class="caption-line">On ' + (per > 1 ? "these pages" : "this page") + ": " + (hasMiss ? vOwn + " of " + vis.length + " owned" : vOwn + " card" + (vOwn === 1 ? "" : "s")) + " · " + money(vVal) +
      " · Tap a card to open it" + (hasMiss ? ", tap a gray slot to see what it costs." : ".") + (pages.length > per ? " " + turnHint() : "") + "</p>"
      : '<p class="empty-msg">' + (D.entries.length ? "Nothing in this binder matches that search." : 'Your collection is empty. <a href="#add" data-go="add">Add your first card</a>.') + "</p>");
  }
  function showBinder(arg) {
    if (arg && arg !== bstate.id) { bstate.id = arg; bstate.at = 0; bstate.q = ""; bstate.sort = arg === "all" ? "value" : "number"; }
    if (!bstate.id) { bstate.id = "all"; bstate.sort = "value"; }
    renderBinder();
  }
  // Opens a set binder (or "all") with options: q (search), sort, sel (a pocket key to show and ring).
  function openBinder(id, o) {
    o = o || {};
    if (id !== bstate.id) { bstate.at = 0; bstate.q = ""; bstate.sort = id === "all" ? "value" : "number"; }
    bstate.id = id;
    if (o.q != null) bstate.q = String(o.q).trim().toLowerCase();
    if (o.sort) bstate.sort = o.sort;
    if (o.sel) { bstate.sel = o.sel; bstate.jump = true; }
    showTab("sets", id, true, true);
  }
  var zoomWishItem = null;
  function wishBtnHTML(item) {
    var W = window.VB && window.VB.wishlist;
    if (!W || !item || !item.id) return "";
    var on = W.has(item.id);
    return '<button type="button" class="btn' + (on ? " wish-on" : " primary") + '" data-wish-toggle="1">' +
      (on ? "On wishlist ✓ (Remove)" : "+ Add to wishlist") + "</button>";
  }
  // A gray slot: the card's picture and, when TCGdex lists the card, its market price. The set list's ids can be the
  // Pokemon TCG API's ("me55-1"); build.py adds the TCGdex id as dexId where it differs (null: TCGdex has no such card).
  function missingPopup(s, i) {
    var c = s.completeList[i], W = window.VB && window.VB.wishlist;
    var dexId = "dexId" in c ? c.dexId : c.id, wishId = dexId || c.id;
    zoomWishItem = { id: wishId, name: c.name, setId: dexId ? dexId.replace(/-[^-]+$/, "") : (s.dexId || ""), setName: s.name, number: c.number, image: c.thumb || "", tcgplayerId: "", setTotal: s.official || "" };
    setZoomImg(c.thumb ? [{ img: c.thumb, thumb: c.thumb, source: "db" }] : [], null);
    var buyUrl = W ? W.tcgplayerUrl(zoomWishItem) : "https://www.tcgplayer.com/search/pokemon/product?q=" + encodeURIComponent(c.name + " " + c.number);
    $("zoomInfo").innerHTML = "<h3>" + esc(c.name) + "</h3><div>" + esc(s.name) + " · #" + esc(c.number) + " · not in your collection</div><dl><dt>Market price</dt><dd id=\"missPrice\">" + (dexId ? "Looking it up on TCGdex…" : "TCGdex doesn't list this card yet, so no price here.") + "</dd></dl>" +
      '<div class="zact">' + wishBtnHTML(zoomWishItem) + '<a class="btn" id="missBuy" href="' + esc(buyUrl) + '" target="_blank" rel="noopener noreferrer">Buy on TCGplayer ↗</a></div>' +
      '<div class="hint">Set completion lists every missing card in a set with its price.</div>';
    $("zoom").hidden = false;
    if (!dexId) return;
    var fxP = W ? W.getEurUsdRate() : Promise.resolve({ rate: 1.08, fallback: true });
    Promise.all([
      fxP,
      fetch("https://api.tcgdex.net/v2/en/cards/" + encodeURIComponent(dexId)).then(function (r) { if (!r.ok) { var err = new Error("HTTP " + r.status); err.status = r.status; throw err; } return r.json(); })
    ]).then(function (res) {
      var fx = res[0], j = res[1];
      var pp = window.VB.completion && window.VB.completion.pickPrice(j.pricing), el = $("missPrice"); if (!el) return;
      var same = zoomWishItem && zoomWishItem.id === wishId;
      if (pp && pp.pid && same) zoomWishItem.tcgplayerId = String(pp.pid);
      var buy = $("missBuy");
      if (buy && W && same) buy.href = W.tcgplayerUrl(zoomWishItem, pp && pp.pid, j.set && j.set.cardCount && j.set.cardCount.official);
      if (!pp) { el.textContent = "TCGdex has no price for this card yet."; return; }
      var fmt = W ? W.formatUsdPrice(pp, fx) : null;
      el.textContent = fmt ? fmt.text + " · " + fmt.source + (pp.upd ? " · " + pp.upd : "") : (pp.cur === "USD" ? money(pp.c) : "€" + (pp.c / 100).toFixed(2)) + " · " + pp.src + (pp.upd ? " · " + pp.upd : "");
    }).catch(function (err) {
      var el = $("missPrice"); if (!el) return;
      el.textContent = err && err.status === 404 ? "TCGdex doesn't list this card yet (" + dexId + "), so no price here."
        : "Couldn't reach TCGdex for a price just now. Try again later.";
    });
  }
  // ---- inspect any card: its big picture and details in the zoom panel, from anywhere a card shows (VB.inspect) ----
  // A magnifier button (VB.inspectBtn) sits in the top-left corner of the card's picture: Add cards, Set completion, the
  // Wishlist, trades. c: { name, variant, set, number, rarity, images: [{img, thumb, source}] or image: url, rows: [[label, value]], note }.
  var INSPECT_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6"/><path d="M15 15l5 5"/></svg>';
  function inspectBtn(attrs, name, small) {
    return '<button type="button" class="insp' + (small ? " sm" : "") + '" ' + attrs + ' aria-label="Inspect ' + esc(name || "this card") + '" title="Inspect">' + INSPECT_SVG + "</button>";
  }
  function bigImg(u) {   // the large picture, where the address says how to ask for it (the pop-up falls back to the small one)
    u = String(u || "");
    if (/\/low\.(webp|png|jpg)$/.test(u)) return u.replace(/\/low\.(webp|png|jpg)$/, "/high.$1");   // TCGdex
    if (/images\.scrydex\.com\/.*\/small$/.test(u)) return u.replace(/\/small$/, "/large");
    if (/images\.pokemontcg\.io\/.*\/[^/_]+\.png$/.test(u)) return u.replace(/\.png$/, "_hires.png");
    if (/tcgplayer-cdn\.tcgplayer\.com\/product\/\d+_\d+w\.jpg$/.test(u)) return u.replace(/_\d+w\.jpg$/, "_in_1000x1000.jpg");   // as scripts/manage/originals.py saves it
    return u;
  }
  function inspect(c) {
    var list = [];
    (c.images && c.images.length ? c.images : c.image ? [{ img: c.image, thumb: c.image, source: "db" }] : []).forEach(function (x) {
      var u = x.img || x.thumb, big = bigImg(u); if (!u) return;
      if (big !== u) list.push({ img: big, thumb: x.thumb, source: x.source });   // falls back to the smaller one if the big one fails
      list.push({ img: u, thumb: x.thumb, source: x.source });
    });
    zoomWishItem = null; openDex = null;
    setZoomImg(list, c.art || null);
    var meta = [c.set, c.number ? "#" + c.number : "", c.rarity].filter(Boolean).join(" · ");
    var rows = (c.rows || []).filter(function (r) { return r && r[1] != null && r[1] !== ""; });
    $("zoomInfo").innerHTML = "<h3>" + esc(c.name) + (c.variant ? ' <span class="var">· ' + esc(c.variant) + "</span>" : "") + "</h3>" + (meta ? "<div>" + esc(meta) + "</div>" : "") +
      (rows.length ? "<dl>" + rows.map(function (r) { return "<dt>" + esc(r[0]) + "</dt><dd>" + esc(r[1]) + "</dd>"; }).join("") + "</dl>" : "") +
      (c.note ? '<div class="hint">' + esc(c.note) + "</div>" : "");
    $("zoom").hidden = false;
    var x = document.querySelector("#zoom .zoom-x"); if (x) x.focus({ preventScroll: true });
  }
  function missingDexPopup(k) {
    zoomWishItem = null;
    setZoomImg([], k.art);
    $("zoomInfo").innerHTML = "<h3>" + pad3(k.dex) + " " + esc(k.name) + "</h3><div>Not in your collection yet</div>" +
      '<div class="zact"><button type="button" class="btn primary" data-wish-search="' + esc(k.name) + '">Search &amp; add to wishlist</button></div>' +
      '<div class="hint">Opens Add cards pre-set to Wishlist so you can pick the exact print you want.</div>';
    $("zoom").hidden = false;
  }
  var bview = $("binder");
  bview.addEventListener("click", function (ev) {
    var a;
    if ((a = ev.target.closest("[data-k]"))) { bstate.sel = a.getAttribute("data-k"); showTab("card", bstate.sel, true, true); return; }
    if ((a = ev.target.closest("[data-miss]"))) { missingPopup(curSet(), +a.getAttribute("data-miss")); return; }
    if ((a = ev.target.closest("#bMissing"))) { bstate.missing = !bstate.missing; a.classList.toggle("on", bstate.missing); a.setAttribute("aria-pressed", bstate.missing); bstate.at = 0; renderBinderBody(); }
  });
  bview.addEventListener("input", function (ev) { if (ev.target.id === "bFind") { bstate.q = ev.target.value.trim().toLowerCase(); bstate.at = 0; renderBinderBody(); } });
  bview.addEventListener("change", function (ev) {
    if (ev.target.id === "bSort") { bstate.sort = ev.target.value; bstate.at = 0; renderBinderBody(); }
    else if (ev.target.id === "bShareAll" && window.VB && window.VB.binders) { window.VB.binders.setAllCards({ shared: ev.target.checked, sharePrices: ev.target.checked ? window.VB.binders.allCards().sharePrices : false }); renderBinder(); }
    else if (ev.target.id === "bShareAllPrices" && window.VB && window.VB.binders) { window.VB.binders.setAllCards({ sharePrices: ev.target.checked }); renderBinder(); }
  });
  bindPager(bview, function () { return bstate.at; }, function (at) { bstate.at = at; renderBinderBody(); });
  $("zoom").addEventListener("click", function () { $("zoom").hidden = true; });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") $("zoom").hidden = true; });

  // ---- unmatched (shown under the All cards binder) + footer ----
  function paintFoot() {
    $("unmatched").innerHTML = !un.length ? "" : "<h2>Not matched (" + un.length + ")</h2><p>These rows are in the export but weren't found in the Pokémon TCG API or TCGdex yet, usually because the cards are too new.</p>" +
      '<table><thead><tr><th></th><th>Card</th><th>Set</th><th class="r">Qty</th><th class="r">Value</th></tr></thead><tbody>' +
      un.map(function (e) { return '<tr><td class="uimg">' + (e.images && e.images.length ? '<span class="src-pc">' + imgTag(e.images, { lazy: true, alt: e.product }) + "</span>" : "") + "</td><td>" + esc(e.product) + "</td><td>" + esc(e.console.replace(/^Pokemon /, "")) + '</td><td class="r">' + e.qty + '</td><td class="r">' + money(e.valueCents) + "</td></tr>"; }).join("") +
      "</tbody></table>";
    $("footText").textContent = "Prices are TCGplayer market prices from JustTCG at each card's own condition (from your notes: no note = Near Mint) and printing, per card. " +
      "Where that exact price doesn't exist the card shows a labelled PriceCharting price from your export (the row price ÷ quantity, not condition-adjusted) or no price; nothing is converted or borrowed from another condition. Card images and set lists come from the Pokémon TCG API and TCGdex. " +
      (costRows.length ? "Cost basis is tracked on " + costRows.length + " entries: " + (gain >= 0 ? "+" : "−") + money(Math.abs(gain)) + " against current value." : "");
  }
  paintFoot();


  // ---- Pokédex tabs: one 4x4 binder per region, in National Dex order, one face card per species ----
  // Face card = your saved pick if it is still in the collection, otherwise the most valuable per card.
  // Picks are keyed by National Dex number -> entry.key (PriceCharting id + row details from build.py),
  // so they survive reloads, rebuilds, and new exports, and old Kanto picks carry over unchanged.
  var DEX = D.dex || [], REG = D.regions || [];
  var regByKey = {}, curReg = null;
  function indexRegions() {   // after setData, the region objects are new ones: find the open region again by key
    clear(regByKey); REG.forEach(function (r) { regByKey[r.key] = r; });
    curReg = (curReg && regByKey[curReg.key]) || REG[0];
  }
  indexRegions();
  var PKEY = "pokemonBinder.kantoPicks.v1"; // name kept so picks saved before the region tabs still load
  var defaults = D.defaultPicks || {};
  var saved = {}, storageOK = true;
  try { saved = JSON.parse(localStorage.getItem(PKEY) || "{}") || {}; } catch (err) { storageOK = false; }
  var has = function (o, k) { return Object.prototype.hasOwnProperty.call(o, k); };
  function rawPick(dex) { return has(saved, dex) ? saved[dex] : defaults[dex]; }
  function resolve(k) {
    var key = rawPick(k.dex);
    if (key) {
      var i = byEntryKey[key];
      if (i == null || k.cards.indexOf(i) < 0) {
        // Row details changed in a new export: fall back to the same PriceCharting product for this species.
        var pc = String(key).split("|")[0];
        i = (byPcId[pc] || []).filter(function (j) { return k.cards.indexOf(j) >= 0; })[0];
      }
      if (i != null && k.cards.indexOf(i) >= 0 && i !== k.cards[0]) return { idx: i, manual: true };
    }
    return { idx: k.cards[0], manual: false }; // no pick, or picked card is gone: most valuable, silently
  }
  function persist() {
    try { localStorage.setItem(PKEY, JSON.stringify(saved)); storageOK = localStorage.getItem(PKEY) !== null; } catch (err) { storageOK = false; }
  }
  function setPick(dex, idx) {
    var k = DEX[dex - 1];
    if (idx == null || idx === k.cards[0]) { if (defaults[dex]) saved[dex] = ""; else delete saved[dex]; }
    else saved[dex] = D.entries[idx].key;
    persist(); refreshDex();
  }
  function effectivePicks() {
    var out = {};
    DEX.forEach(function (k) { if (k.cards.length) { var r = resolve(k); if (r.manual) out[k.dex] = D.entries[r.idx].key; } });
    return out;
  }
  function regionStats(r) {
    var ks = DEX.slice(r.start - 1, r.end), got = 0, val = 0, manual = 0;
    ks.forEach(function (k) { if (k.cards.length) { var x = resolve(k); got++; val += D.entries[x.idx].unitCents; if (x.manual) manual++; } });
    return { n: ks.length, got: got, val: val, manual: manual, pct: Math.round(1000 * got / ks.length) / 10 };
  }
  var PIN = '<svg viewBox="0 0 24 24" width="12" height="12" aria-hidden="true"><path fill="currentColor" d="M16 3l5 5-3 1-4 4 1 5-2 2-4-4-5 5-1-1 5-5-4-4 2-2 5 1 4-4z"/></svg>';
  var pad3 = function (n) { return "#" + String(n).padStart(3, "0"); };
  function slotHTML(k, sub) {
    var dexNo = pad3(k.dex), subTag = sub ? '<span class="vsubreg">' + esc(sub) + "</span>" : "";
    if (!k.cards.length) {
      return '<div class="vslot miss dex" role="button" tabindex="0" data-find="' + k.dex + '" title="' + esc(dexNo + " " + k.name + " · not owned · click to add to wishlist") + '"><img class="sil" loading="lazy" src="' + esc(k.art) + '" alt="">' +
        '<span class="mno">' + dexNo + '</span><span class="mnm">' + esc(k.name) + "</span>" + subTag + "</div>";
    }
    var r = resolve(k), e = D.entries[r.idx], others = k.cards.length - 1;
    return '<div class="vslot own dex kslot' + (r.manual ? " picked" : "") + pcCls(e.images) + '" role="button" tabindex="0" data-dex="' + k.dex + '" title="' +
      esc(dexNo + " " + k.name + " · " + e.product + " · " + e.console.replace(/^Pokemon /, "") + " · " + money(e.unitCents)) + '">' +
      imgTag(e.images, { lazy: true, alt: e.name, art: k.art }) + '<span class="dexno">' + dexNo + "</span>" +
      (others ? '<span class="plusn" title="' + others + " other card" + (others === 1 ? "" : "s") + ' of this Pokémon">+' + others + "</span>" : "") +
      (r.manual ? '<span class="vpin" title="Your pick (not the most valuable)">' + PIN + "</span>" : "") + subTag +
      (others ? '<button class="cyc prev" data-cycle="-1" title="Previous card" aria-label="Previous card">‹</button><button class="cyc next" data-cycle="1" title="Next card" aria-label="Next card">›</button>' : "") + "</div>";
  }
  var dexAt = 0, flashDex = null;
  function totalGot() { return DEX.filter(function (k) { return k.cards.length; }).length; }
  // Region tiles: buttons on the Pokédex (data-region), links on the Binders list (link = true).
  function regionTiles(link) {
    var C = 2 * Math.PI * 26;
    return '<div class="rtiles"' + (link ? "" : ' role="tablist" aria-label="Region"') + ">" + REG.map(function (r) {
      var s = regionStats(r), on = !link && r === curReg, pct = s.n ? Math.round(100 * s.got / s.n) : 0;
      var attrs = link ? '<a class="rtile" href="' + dexHash(r) + '" data-go="dex/' + r.key + '"' : '<button type="button" role="tab" class="rtile' + (on ? " on" : "") + '" aria-selected="' + on + '" data-region="' + r.key + '"';
      return attrs + ' style="--rc:' + (REGION_COLORS[r.key] || "#3A3F47") + '" title="' + esc(r.name + " · " + pad3(r.start) + "–" + pad3(r.end) + (r.note ? " · " + r.note : "")) + '">' +
        '<span class="rring"><svg viewBox="0 0 64 64" aria-hidden="true"><circle class="rt" cx="32" cy="32" r="26"/>' +
        (s.got ? '<circle class="rp" cx="32" cy="32" r="26" stroke-dasharray="' + (C * s.got / s.n).toFixed(2) + " " + C.toFixed(2) + '"/>' : "") + "</svg><b>" + pct + "%</b></span>" +
        '<span class="rname">' + esc(r.name) + '</span><span class="rcount">' + s.got + " / " + s.n + "</span>" + (link ? "</a>" : "</button>");
    }).join("") + "</div>";
  }
  function regionBody(r) {
    var s = regionStats(r), sub = r.sub;
    var cells = DEX.slice(r.start - 1, r.end).map(function (k) { return slotHTML(k, sub && k.dex >= sub.start && k.dex <= sub.end ? sub.name : ""); });
    var pages = chunkPages(cells, 16, EMPTY);
    dexAt = clampAt(dexAt, pages.length);
    return regionTiles() + '<div class="rhead"><h2>' + esc(r.name) + " <span>" + s.got + " of " + s.n + " · " + pad3(r.start) + "–" + pad3(r.end) + (r.note ? " · " + esc(r.note) : "") + "</span></h2>" +
      '<span class="rlinks"><button type="button" class="link" data-act="export" title="Download your picks (all regions) as picks.json">Export picks</button>' +
      '<button type="button" class="link" data-act="import" title="Load a picks.json file">Import picks</button><input type="file" id="picksFile" accept=".json,application/json" hidden></span></div>' +
      (storageOK ? "" : '<div class="warn">This browser is not saving picks for local files. Use Export picks, then drop the file at data/picks.json and rebuild.</div>') +
      spreadHTML(pages, dexAt, REGION_COLORS[r.key] || "#3A3F47", 4) +
      '<p class="footnote">+1 means you own other cards of that Pokémon. Open a slot to pick which one shows. ' + turnHint() + "</p>";
  }
  var openDex = null, dexBuilt = false;
  function refreshDex() {
    if (!$("dexBody")) {
      $("dexView").innerHTML = '<div class="phead"><div><h1 class="title">Pokédex</h1><p class="subl"><b>' + totalGot().toLocaleString("en-US") + "</b> of " + DEX.length.toLocaleString("en-US") +
        ' species. Each slot shows your best card of that Pokémon.</p></div>' + searchPill("dexFind", "Find a Pokémon or #") + '</div><div id="dexBody"></div>';
    }
    $("dexBody").innerHTML = regionBody(curReg); dexBuilt = true;
    if (flashDex) { var el = $("dexBody").querySelector('[data-dex="' + flashDex + '"],[data-find="' + flashDex + '"]'); if (el) el.classList.add("flash"); flashDex = null; }
    if (openDex) openSlot(openDex);
  }
  function showRegion(key, scroll) {
    var r = regByKey[key] || REG[0]; if (r !== curReg) dexAt = 0;
    curReg = r; refreshDex();
    try { history.replaceState(null, "", dexHash(curReg)); } catch (err) {}
    if (scroll) window.scrollTo({ top: 0 });
  }
  function dexHash(r) { return r === REG[0] ? "#pokedex" : "#pokedex-" + r.key; }
  // Shows the region and page that hold this National Dex number, with the slot highlighted.
  function placeDex(d) {
    var r = REG.filter(function (x) { return d >= x.start && d <= x.end; })[0]; if (!r) return null;
    curReg = r; dexAt = Math.floor((d - r.start) / 16); flashDex = d; return r;
  }
  function dexJump(d) { var r = placeDex(d); if (r) showTab("dex", r.key, true, true); }
  function findSpecies(q) {
    q = String(q || "").trim().toLowerCase().replace(/^#/, "");
    if (!q) return null;
    if (/^\d+$/.test(q)) return +q >= 1 && +q <= DEX.length ? +q : null;
    var hit = DEX.filter(function (k) { return k.name.toLowerCase().indexOf(q) === 0; })[0] || DEX.filter(function (k) { return k.name.toLowerCase().indexOf(q) >= 0; })[0];
    return hit ? hit.dex : null;
  }
  $("dexView").addEventListener("input", function (ev) {
    if (ev.target.id !== "dexFind") return;
    var d = findSpecies(ev.target.value); if (!d) return;
    placeDex(d); refreshDex();
    try { history.replaceState(null, "", dexHash(curReg)); } catch (err) {}
  });
  bindPager($("dexView"), function () { return dexAt; }, function (at) { dexAt = at; refreshDex(); });
  function dexSummaries() {
    return REG.map(function (r) {
      var s = regionStats(r), best = null;
      DEX.slice(r.start - 1, r.end).forEach(function (k) { if (!k.cards.length) return; var e = D.entries[resolve(k).idx]; if (e.images && e.images.length && (!best || e.unitCents > best.unitCents)) best = e; });
      return { id: "dex:" + r.key, kind: "dex", key: r.key, name: r.name + " Pokédex", region: r.name, color: REGION_COLORS[r.key] || "#3A3F47", have: s.got, total: s.n, pct: s.got / s.n,
        valueCents: s.val, cover: best ? best.images : null, line: s.got + " of " + s.n + " species", go: "dex/" + r.key };
    });
  }
  function openSlot(dex) {
    openDex = dex;
    var k = DEX[dex - 1], r = resolve(k), e = D.entries[r.idx];
    setZoomImg(e.images, k.art);
    $("zoomInfo").innerHTML = '<div class="swap"><h3>' + pad3(k.dex) + " " + esc(k.name) + "</h3><div>In binder: " + esc(e.product) + " · " + esc(e.console.replace(/^Pokemon /, "")) +
      (r.manual ? ' <span class="pinned">' + PIN + " your pick</span>" : " (most valuable)") +
      (firstSrc(e.images) === "db" ? "" : firstSrc(e.images) === "pc" ? "<br><small>No card-database image; PriceCharting photo shown.</small>" : "<br><small>No card image yet; official artwork shown.</small>") + "</div>" +
      (r.manual ? '<button class="btn" data-reset="1">Reset to most valuable</button>' : "") +
      '<table class="others"><thead><tr><th>Card</th><th>Set</th><th class="r">Per card</th><th></th></tr></thead><tbody>' +
      k.cards.map(function (i, n) {
        var c = D.entries[i], cur = i === r.idx;
        return "<tr" + (cur ? ' class="pick"' : "") + "><td>" + esc(c.product) + (c.qty > 1 ? " ×" + c.qty : "") + (n === 0 ? ' <small class="mv">most valuable</small>' : "") +
          (c.species.length > 1 ? ' <small class="mv">also ' + c.species.filter(function (d) { return d !== k.dex; }).map(function (d) { return esc(DEX[d - 1].name); }).join(", ") + "</small>" : "") +
          "</td><td>" + esc(c.console.replace(/^Pokemon /, "")) + '</td><td class="r">' + money(c.unitCents) + '</td><td class="r">' +
          (cur ? '<span class="inb">In binder</span>' : '<button class="btn sm" data-use="' + i + '">Use this card</button>') + "</td></tr>";
      }).join("") + "</tbody></table>" +
      '<div class="hint">Picks save automatically.</div></div>';
    $("zoom").hidden = false;
  }
  $("zoomInfo").addEventListener("click", function (ev) {
    if (ev.target.closest("a")) { ev.stopPropagation(); return; }
    var wt = ev.target.closest("[data-wish-toggle]");
    if (wt && zoomWishItem && window.VB && window.VB.wishlist) {
      ev.stopPropagation();
      var on = window.VB.wishlist.toggle(zoomWishItem);
      wt.classList.toggle("wish-on", on);
      wt.classList.toggle("primary", !on);
      wt.textContent = on ? "On wishlist ✓ (Remove)" : "+ Add to wishlist";
      return;
    }
    var ws = ev.target.closest("[data-wish-search]");
    if (ws) {
      ev.stopPropagation();
      var nm = ws.getAttribute("data-wish-search");
      $("zoom").hidden = true;
      if (window.VB && window.VB.manage && window.VB.manage.openAdd) window.VB.manage.openAdd("wishlist", nm);
      else showTab("add", null, true, true);
      return;
    }
    if (!ev.target.closest(".swap")) return;
    ev.stopPropagation(); // keep the swap panel open
    var u = ev.target.closest("[data-use]"), rs = ev.target.closest("[data-reset]");
    if (u) setPick(openDex, +u.getAttribute("data-use"));
    else if (rs) setPick(openDex, null);
  });
  $("zoom").addEventListener("click", function () { openDex = null; });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") openDex = null; });
  $("dexView").addEventListener("click", function (ev) {
    var reg = ev.target.closest("[data-region]");
    if (reg) { showRegion(reg.getAttribute("data-region"), false); return; }
    var act = ev.target.closest("[data-act]");
    if (act) {
      if (act.getAttribute("data-act") === "export") {
        var blob = new Blob([JSON.stringify({ version: 1, exported: new Date().toISOString(), source: D.source, picks: effectivePicks() }, null, 2) + "\n"], { type: "application/json" });
        var a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "picks.json";
        document.body.appendChild(a); a.click(); setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
      } else $("picksFile").click();
      return;
    }
    var miss = ev.target.closest(".vslot.miss.dex[data-find]");
    if (miss) { var mk = DEX[+miss.getAttribute("data-find") - 1]; if (mk) missingDexPopup(mk); return; }
    var el = ev.target.closest(".kslot[data-dex]"); if (!el) return;
    var dex = +el.getAttribute("data-dex"), cyc = ev.target.closest("[data-cycle]");
    if (cyc) {
      var k = DEX[dex - 1], pos = k.cards.indexOf(resolve(k).idx), n = k.cards.length;
      setPick(dex, k.cards[(pos + +cyc.getAttribute("data-cycle") + n) % n]);
      return;
    }
    openSlot(dex);
  });
  $("dexView").addEventListener("change", function (ev) {
    if (ev.target.id !== "picksFile" || !ev.target.files[0]) return;
    var fr = new FileReader();
    fr.onload = function () {
      try {
        var j = JSON.parse(fr.result), p = (j && j.picks) || j || {};
        var next = {};
        Object.keys(defaults).forEach(function (d) { next[d] = ""; });
        Object.keys(p).forEach(function (d) { if (typeof p[d] === "string" && +d >= 1 && +d <= DEX.length) next[d] = p[d]; });
        saved = next; persist(); refreshDex();
        alert("Imported " + Object.keys(p).length + " pick(s).");
      } catch (err) { alert("That file is not a valid picks.json: " + err.message); }
    };
    fr.readAsText(ev.target.files[0]);
  });
  // ---- tabs and routes: each tab owns a <main>; feature scripts register more through VB.registerTab ----
  // #home, #binders, #binder/<set key | all>, #mybinder/<id>, #card/<pocket key>, #pokedex[-region], #value, #set-completion, #add
  var VIEWS = { sets: ["binder"], dex: ["dexView"] }, EXT = { sets: { show: showBinder, hash: "binder" } };
  var NAV = { sets: "binders", mybinder: "binders", card: "binders" };  // pages without their own sidebar item
  var curTab = null, curArg = null;
  function showTab(tab, arg, scroll, push) {
    if (!VIEWS[tab]) tab = VIEWS.home ? "home" : "sets";
    if (curTab && curTab !== tab && EXT[curTab] && EXT[curTab].leave) EXT[curTab].leave();
    curTab = tab; curArg = arg == null || arg === "" ? null : arg;
    var nav = NAV[tab] || tab;
    document.querySelectorAll(".tabs button[data-tab]").forEach(function (x) { var on = x.getAttribute("data-tab") === nav; x.classList.toggle("on", on); x.setAttribute("aria-selected", on); });
    // On phones, a tab from the More menu lights up More (Add cards isn't a tab, so it lights nothing).
    if (moreBtn) moreBtn.classList.toggle("on", !PRIMARY[nav] && !!document.querySelector('.tabs button[data-tab="' + nav + '"]'));
    document.documentElement.setAttribute("data-view", tab);
    Object.keys(VIEWS).forEach(function (t) { VIEWS[t].forEach(function (id) { if ($(id)) $(id).hidden = t !== tab; }); });
    $("unmatched").hidden = true; $("zoom").hidden = true;
    $("foot").hidden = tab !== "sets" && tab !== "value";
    var h = tab === "dex" ? dexHash(regByKey[curArg] || curReg) : "#" + EXT[tab].hash + (curArg != null ? "/" + encodeURIComponent(curArg) : "");
    try { if (push && location.hash !== h) history.pushState(null, "", h); else history.replaceState(null, "", h); } catch (err) {}
    if (tab === "dex") showRegion(curArg || curReg.key, false);
    else EXT[tab].show(curArg);
    if (scroll) window.scrollTo({ top: 0 });
  }
  // tab is a tab name ("sets", "dex") or its hash ("binder")
  function go(tab, arg) {
    if (!VIEWS[tab]) tab = Object.keys(EXT).filter(function (t) { return EXT[t].hash === tab; })[0] || tab;
    showTab(tab, arg, true, true);
  }
  document.querySelector(".tabs").addEventListener("click", function (ev) {
    var b = ev.target.closest("button[data-tab]"); if (b) go(b.getAttribute("data-tab"), null);
  });

  // ---- phones: the tabs are a bottom bar with Home, Binders, Wishlist and Pokédex; the rest open from More ----
  // The menu is built when it opens, from the tab buttons there are then (the hosted site adds Friends, Account, Admin).
  var PRIMARY = { home: 1, binders: 1, wishlist: 1, dex: 1 };
  var moreBtn = document.querySelector(".tabs .more"), moreSheet = null;
  function closeMore(refocus) {
    if (!moreSheet) return;
    moreSheet.remove(); moreSheet = null; moreBtn.setAttribute("aria-expanded", "false");
    if (refocus) moreBtn.focus();
  }
  function openMore() {
    var items = Array.prototype.filter.call(document.querySelectorAll(".tabs button[data-tab]"), function (b) { return !PRIMARY[b.getAttribute("data-tab")]; });
    moreSheet = document.createElement("div"); moreSheet.className = "more-sheet";
    moreSheet.innerHTML = '<div class="ms-card" role="menu" aria-label="More">' + items.map(function (b) {
      var t = b.getAttribute("data-tab");
      var badge = b.getAttribute("data-badge");   // a count the hosted site's Trades tab sets
      return '<button type="button" role="menuitem" data-tab="' + esc(t) + '"' + (b.classList.contains("on") ? ' class="on" aria-current="page"' : "") +
        (badge ? ' data-badge="' + esc(badge) + '" aria-label="' + esc(b.getAttribute("aria-label") || b.textContent) + '"' : "") + ">" + esc(b.textContent) + "</button>";
    }).join("") + "</div>";
    document.body.appendChild(moreSheet); moreBtn.setAttribute("aria-expanded", "true");
    var first = moreSheet.querySelector("button"); if (first) first.focus();
    moreSheet.addEventListener("click", function (ev) {
      var b = ev.target.closest("button[data-tab]");
      if (b) { closeMore(false); go(b.getAttribute("data-tab"), null); }
      else if (!ev.target.closest(".ms-card")) closeMore(true);   // the dimmed area around the menu
    });
    moreSheet.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") { ev.stopPropagation(); closeMore(true); return; }
      if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
      var bs = Array.prototype.slice.call(moreSheet.querySelectorAll("button")), i = bs.indexOf(document.activeElement);
      ev.preventDefault(); bs[(i + (ev.key === "ArrowDown" ? 1 : bs.length - 1)) % bs.length].focus();
    });
  }
  if (moreBtn) moreBtn.addEventListener("click", function () { if (moreSheet) closeMore(true); else openMore(); });
  window.addEventListener("resize", function () { if (moreSheet && window.innerWidth > 760) closeMore(false); });
  // data-go="tab" or "tab/arg" on any link or button
  document.addEventListener("click", function (ev) {
    var a = ev.target.closest("[data-go]"); if (!a) return;
    ev.preventDefault();
    var g = a.getAttribute("data-go"), i = g.indexOf("/");
    go(i < 0 ? g : g.slice(0, i), i < 0 ? null : g.slice(i + 1));
  });
  document.addEventListener("keydown", function (ev) {
    var t = ev.target;
    if ((ev.key === "Enter" || ev.key === " ") && t.getAttribute && t.getAttribute("role") === "button" && t.tagName !== "BUTTON") { ev.preventDefault(); t.click(); }
  });
  var lastPer = perSpread();
  window.addEventListener("resize", function () {
    var p = perSpread(); if (p === lastPer) return; lastPer = p;
    if (curTab === "dex") refreshDex(); else if (curTab && EXT[curTab]) EXT[curTab].show(curArg);
  });

  // ---- live updates: swap in rebuilt page data without reloading the page ----
  // After a card change, an upload or an image fill, the server rebuilds binder-data.js. refreshData() loads that file,
  // setData() copies it into D in place (the feature scripts hold D, D.totals, D.history, VB.pockets, ... by reference),
  // derives everything again, lets the feature scripts redo their own lookups (onData), and redraws the open tab.
  var dataHooks = [];
  var QUIET = { add: 1, wishlist: 1, friends: 1, account: 1, admin: 1, trades: 1 };   // tabs that don't show the collection, or would lose what you typed
  var isPlain = function (x) { return !!x && typeof x === "object" && !Array.isArray(x); };
  function fill(dst, src) {   // replace dst's contents with src's, keeping dst itself
    if (Array.isArray(dst)) { dst.length = 0; Array.prototype.push.apply(dst, src || []); return; }
    clear(dst); Object.keys(src || {}).forEach(function (k) { dst[k] = src[k]; });
  }
  function setData(fresh) {
    if (!fresh || fresh === D || !Array.isArray(fresh.entries)) return false;
    Object.keys(D).forEach(function (k) { if (!(k in fresh)) delete D[k]; });
    Object.keys(fresh).forEach(function (k) {
      var a = D[k], b = fresh[k];
      if ((Array.isArray(a) && Array.isArray(b)) || (isPlain(a) && isPlain(b))) fill(a, b); else D[k] = b;
    });
    if (D.dex !== DEX) { fill(DEX, D.dex); D.dex = DEX; }
    if (D.regions !== REG) { fill(REG, D.regions); D.regions = REG; }
    T = D.totals; PR = D.pricing || {}; defaults = D.defaultPicks || {};
    derive(); indexRegions(); paintSideFoot(); paintFoot();
    if (openDex && !(DEX[openDex - 1] && DEX[openDex - 1].cards.length)) { openDex = null; $("zoom").hidden = true; }   // its last card is gone
    dataHooks.forEach(function (f) { try { f(); } catch (err) { console.error(err); } });
    redraw();
    return true;
  }
  function redraw() {
    if (!curTab || QUIET[curTab]) return;
    if (curTab !== "dex") $("dexView").innerHTML = "";   // its header (species count) is drawn once; the next visit draws it again
    var view = $(VIEWS[curTab][0]), f = document.activeElement;
    // Don't pull a field out from under someone typing in it; the next time the tab opens it draws the new data.
    if (view && f && view.contains(f) && /^(INPUT|SELECT|TEXTAREA)$/.test(f.tagName)) return;
    if (curTab === "dex") { $("dexView").innerHTML = ""; refreshDex(); }
    else EXT[curTab].show(curArg);
  }
  // Runs a page-data script (binder-data.js sets window.BINDER_DATA) and returns its data, leaving the running app's copy in place.
  function loadDataScript(url) {
    return new Promise(function (ok, fail) {
      var keep = window.BINDER_DATA, s = document.createElement("script");
      var done = function () { var got = window.BINDER_DATA; window.BINDER_DATA = keep; s.remove(); return got; };
      s.src = url;
      s.onload = function () { var got = done(); if (got && got !== keep) ok(got); else fail(new Error("the page data didn't load")); };
      s.onerror = function () { done(); fail(new Error("couldn't load the page data")); };
      document.head.appendChild(s);
    });
  }
  // The hosted site sets window.VB_LOAD_DATA (it asks the API where the data is); locally it's binder-data.js next to the page.
  var loadChain = Promise.resolve(), queuedLoad = null;
  function refreshData() {
    if (queuedLoad) return queuedLoad;   // one that hasn't started yet will already get the newest data
    var p = loadChain.then(function () {
      queuedLoad = null;
      return window.VB_LOAD_DATA ? window.VB_LOAD_DATA() : loadDataScript("binder-data.js?t=" + Date.now());
    }).then(setData);
    queuedLoad = p; loadChain = p.catch(function () {});
    return p;
  }

  // Inline SVG line chart with a filled area (no libraries). pts = [{date: "YYYY-MM-DD", y}], fmt formats y values.
  var fmtDate = function (d) { var t = new Date(d + "T12:00:00"); return isNaN(t) ? d : t.toLocaleDateString("en-US", { month: "short", day: "numeric" }); };
  function lineChart(pts, fmt, label, o) {
    o = o || {};
    var W = o.w || 720, Hh = o.h || 240, L = o.axis === false ? 6 : 56, R = 10, Tp = 14, B = o.axis === false ? 8 : 30;
    var ts = pts.map(function (p) { return Date.parse(p.date + "T12:00:00"); });
    var t0 = ts[0], t1 = ts[ts.length - 1], span = t1 - t0 || 1;
    var ys = pts.map(function (p) { return p.y; }), lo = Math.min.apply(null, ys), hi = Math.max.apply(null, ys);
    if (hi === lo) { hi += Math.max(1, hi * 0.05); lo = Math.max(0, lo - Math.max(1, lo * 0.05)); }
    var padY = (hi - lo) * 0.12; lo = Math.max(0, lo - padY); hi += padY;
    var X = function (t) { return pts.length === 1 ? L + (W - L - R) / 2 : L + (W - L - R) * (t - t0) / span; };
    var Y = function (y) { return Tp + (Hh - Tp - B) * (1 - (y - lo) / (hi - lo)); };
    var grid = "", xl = "", i;
    if (o.axis !== false) {
      for (i = 0; i <= 3; i++) { var gy = lo + (hi - lo) * i / 3; grid += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(gy).toFixed(1) + '" y2="' + Y(gy).toFixed(1) + '" class="gl"/><text x="' + (L - 8) + '" y="' + (Y(gy) + 4).toFixed(1) + '" class="ya">' + esc(fmt(gy)) + "</text>"; }
      var lastX = -1e9, xs = pts.map(function (p, j) { return X(ts[j]); });
      pts.forEach(function (p, j) {
        var x = xs[j], end = j === pts.length - 1;
        if (x - lastX < 56 || (!end && xs[pts.length - 1] - x < 56)) return;  // labels need about 56 units each
        // the last label ends at its point: centered there, it would run past the chart's right edge and be cut off
        lastX = x; xl += '<text x="' + x.toFixed(1) + '" y="' + (Hh - 8) + '" class="xa' + (end && pts.length > 1 ? " xe" : "") + '">' + esc(fmtDate(p.date)) + "</text>";
      });
    }
    var path = pts.map(function (p, j) { return (j ? "L" : "M") + X(ts[j]).toFixed(1) + " " + Y(p.y).toFixed(1); }).join(" ");
    var area = pts.length > 1 ? '<path class="area" d="' + path + " L" + X(t1).toFixed(1) + " " + (Hh - B) + " L" + X(t0).toFixed(1) + " " + (Hh - B) + ' Z"/>' : "";
    var dots = pts.map(function (p, j) { return '<circle cx="' + X(ts[j]).toFixed(1) + '" cy="' + Y(p.y).toFixed(1) + '" r="' + (j === pts.length - 1 ? 5 : 3.5) + '"/>'; }).join("");
    // What the hover tooltip shows for each point (see lcShow): the value (o.tip, else fmt), the day, the change since the
    // point before, and the point's own note (the Value tab passes the card count).
    var tip = o.tip || fmt, read = pts.map(function (p, j) {
      var prev = pts[j - 1], d = prev ? p.y - prev.y : 0;
      return { x: +X(ts[j]).toFixed(1), y: +Y(p.y).toFixed(1), v: tip(p.y), day: fmtDay(p.date), note: p.note || "", dir: d > 0 ? "up" : d < 0 ? "down" : "",
               chg: prev ? (d > 0 ? "▲ " : d < 0 ? "▼ " : "") + (d ? tip(Math.abs(d)) : "No change") + " since " + fmtDate(prev.date) : "" };
    });
    return '<div class="lcwrap"><svg class="lchart" viewBox="0 0 ' + W + " " + Hh + '" role="img" tabindex="0" aria-label="' + esc(label + " (arrow keys step through the days)") +
      '" data-pts="' + esc(JSON.stringify(read)) + '"><defs><linearGradient id="lcfill" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#2347E8" stop-opacity=".22"/><stop offset="1" stop-color="#2347E8" stop-opacity="0"/></linearGradient></defs>' +
      grid + area + '<line class="lcguide" x1="0" x2="0" y1="' + Tp + '" y2="' + (Hh - B) + '"/><path class="line" d="' + path + '"/>' + dots + xl +
      '</svg><div class="lctip" hidden></div></div>';
  }
  var fmtDay = function (d) { var t = new Date(d + "T12:00:00"); return isNaN(t) ? d : t.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", year: "numeric" }); };

  // Hover, tap and keyboard readout for every lineChart: a guide line snaps to the nearest day and a tooltip shows its value.
  // One set of document listeners serves every chart, since pages redraw their charts as HTML strings.
  var lcOn = null;   // the chart showing a readout
  function lcData(svg) { return svg._pts || (svg._pts = JSON.parse(svg.getAttribute("data-pts") || "[]")); }
  function lcHide() {
    if (!lcOn) return;
    var svg = lcOn; lcOn = null;
    svg.querySelector(".lcguide").classList.remove("on");
    svg.querySelectorAll("circle.on").forEach(function (c) { c.classList.remove("on"); c.setAttribute("r", c.getAttribute("data-r")); });
    var tipEl = svg.parentNode.querySelector(".lctip"); if (tipEl) tipEl.hidden = true;
  }
  function lcShow(svg, i) {
    var pts = lcData(svg), p = pts[i], wrap = svg.parentNode, tipEl = wrap.querySelector(".lctip");
    if (!p || !tipEl) return;
    if (lcOn && lcOn !== svg) lcHide();
    lcOn = svg; svg._i = i;
    var g = svg.querySelector(".lcguide"); g.setAttribute("x1", p.x); g.setAttribute("x2", p.x); g.classList.add("on");
    svg.querySelectorAll("circle").forEach(function (c, j) {
      if (!c.hasAttribute("data-r")) c.setAttribute("data-r", c.getAttribute("r"));
      c.classList.toggle("on", j === i); c.setAttribute("r", j === i ? 6 : c.getAttribute("data-r"));
    });
    tipEl.replaceChildren();   // text only (textContent), never HTML
    [["v", p.v], ["d", p.day], ["c " + p.dir, p.chg], ["n", p.note]].forEach(function (row) {
      if (!row[1]) return;
      var el = document.createElement(row[0] === "v" ? "b" : "span"); el.className = row[0]; el.textContent = row[1]; tipEl.appendChild(el);
    });
    tipEl.hidden = false;
    var vb = svg.viewBox.baseVal, r = svg.getBoundingClientRect(), wr = wrap.getBoundingClientRect();
    var px = r.left - wr.left + p.x * r.width / vb.width, py = r.top - wr.top + p.y * r.height / vb.height;
    var tw = tipEl.offsetWidth, th = tipEl.offsetHeight, top = py - th - 14;
    tipEl.style.left = Math.max(0, Math.min(px - tw / 2, wr.width - tw)) + "px";
    tipEl.style.top = (top < 0 ? py + 16 : top) + "px";   // below the point when there's no room above it
  }
  function lcNearest(svg, clientX) {
    var pts = lcData(svg), r = svg.getBoundingClientRect(), x = (clientX - r.left) * svg.viewBox.baseVal.width / r.width, best = 0;
    pts.forEach(function (p, j) { if (Math.abs(p.x - x) < Math.abs(pts[best].x - x)) best = j; });
    return best;
  }
  function lcPointer(ev) {
    var svg = ev.target.closest ? ev.target.closest("svg.lchart[data-pts]") : null;
    if (!svg) { if (lcOn && lcOn !== document.activeElement) lcHide(); return; }
    if (lcData(svg).length) lcShow(svg, lcNearest(svg, ev.clientX));
  }
  document.addEventListener("pointermove", lcPointer, { passive: true });
  document.addEventListener("pointerdown", lcPointer, { passive: true });   // a tap shows a day on touch screens; a tap elsewhere hides it
  document.addEventListener("focusin", function (ev) {
    var svg = ev.target.closest ? ev.target.closest("svg.lchart[data-pts]") : null;
    if (svg && lcData(svg).length) lcShow(svg, svg._i != null ? svg._i : lcData(svg).length - 1);
  });
  document.addEventListener("focusout", function (ev) { if (ev.target === lcOn) lcHide(); });
  document.addEventListener("keydown", function (ev) {
    var svg = ev.target.closest ? ev.target.closest("svg.lchart[data-pts]") : null;
    if (!svg) return;
    var n = lcData(svg).length, i = svg._i != null ? svg._i : n - 1;
    var to = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: n - 1 }[ev.key];
    if (to == null) { if (ev.key === "Escape") lcHide(); return; }
    ev.preventDefault(); lcShow(svg, Math.max(0, Math.min(n - 1, to)));
  });

  // Shared helpers for the feature scripts (binders.js, home.js, ...), which load after this file.
  window.VB = {
    capHTML: capHTML, chip: chip, gradeChip: gradeChip, priceChips: priceChips, priceDetail: priceDetail, WEAR: WEAR,
    D: D, $: $, money: money, esc: esc, numKey: numKey, imgTag: imgTag, placeholder: placeholder, pcCls: pcCls, firstSrc: firstSrc, setZoomImg: setZoomImg,
    setData: setData, refreshData: refreshData, loadDataScript: loadDataScript, onData: function (f) { dataHooks.push(f); },
    DEX: DEX, REG: REG, byEntryKey: byEntryKey, byPcId: byPcId, setsByKey: setsByKey, showTab: showTab, go: go,
    pockets: pockets, pocketByKey: byKey, colorFor: colorFor, REGION_COLORS: REGION_COLORS, setSummary: setSummary, allSummary: allSummary, dexSummaries: dexSummaries, regionTiles: regionTiles, totalGot: totalGot,
    dexFace: function (d) { var k = DEX[d - 1]; return k && k.cards.length ? resolve(k).idx : null; }, dexJump: dexJump, pad3: pad3,
    openBinder: openBinder, searchPill: searchPill, selectPill: selectPill, spreadHTML: spreadHTML, chunkPages: chunkPages, bindPager: bindPager, clampAt: clampAt, perSpread: perSpread,
    lineChart: lineChart, fmtDate: fmtDate, inspect: inspect, inspectBtn: inspectBtn, bigImg: bigImg,
    // leave (optional) runs when another tab opens over this one
    registerTab: function (tab, viewId, show, hash, leave) { VIEWS[tab] = [viewId]; EXT[tab] = { show: show, hash: hash || tab, leave: leave }; }
  };

  // #pokedex = Kanto (kept from the Kanto-only version), #pokedex-johto, ...; other tabs use their own hash.
  // Runs on DOMContentLoaded, i.e. after the feature scripts below this one have registered their tabs.
  function route() {
    var hm = /^#pokedex(?:-([a-z]+))?$/.exec(location.hash);
    if (hm) { showTab("dex", hm[1] && regByKey[hm[1]] ? hm[1] : REG[0].key, false); return; }
    var h = location.hash.slice(1), cut = h.indexOf("/"), head = cut < 0 ? h : h.slice(0, cut), arg = null;
    if (cut >= 0) { try { arg = decodeURIComponent(h.slice(cut + 1)); } catch (err) { arg = h.slice(cut + 1); } }
    var tab = Object.keys(EXT).filter(function (t) { return EXT[t].hash === head; })[0];
    showTab(tab || "home", arg, false);
  }
  window.addEventListener("popstate", route);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", route); else setTimeout(route, 0);
})();
