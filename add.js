// Add cards: search TCGdex by name or list a whole set (newest sets first or by price, optionally one rarity), pick a card from the result grid, choose its
// printing, condition and quantity in the Add panel (a bottom sheet on phones), and save it to data/collection.csv through
// scripts/serve.py (or the hosted API). Also gives the card page its save / remove calls and Set completion its quick-add
// dialog (the same panel). Needs the local server; on a plain file:// page it says so.
// The server prices and rebuilds the page data after each change; the banner follows that build, then loads the new data
// into the open page (VB.refreshData), so nobody has to reload.
(function () {
  "use strict";
  var VB = window.VB; if (!VB) return; // no binder-data.js yet
  var $ = VB.$, esc = VB.esc, money = VB.money;
  var CONDS = [["NM", "Near Mint"], ["LP", "Lightly Played"], ["MP", "Moderately Played"], ["HP", "Heavily Played"], ["DMG", "Damaged"]];
  var WEAR = {}; CONDS.forEach(function (c) { WEAR[c[0]] = c[1]; });
  var POCKET = /tcg pocket/i;
  var PAGE = 24;   // results per page: 6 rows of 4 on a laptop, 12 rows of 2 on a phone; Show more adds as many again   // digital-only cards: left out of search and of the set picker
  var view = $("addView"), up = false, drawn = null, changes = 0, build = null, timer = null, dest = "collection", pendingQ = "";
  var fresh = "", gen = 0, waiters = [];   // fresh: "" until the build ends, then "loading", "done" or "failed"
  var q = { name: "", setId: "", setName: "", number: "", sort: "newest", rarity: "" };   // the search on screen
  var SORTS = [["newest", "Newest set first"], ["oldest", "Oldest set first"], ["price_desc", "Price: high to low"], ["price_asc", "Price: low to high"]];
  // Rarity filters: the same keys as RARITY_GROUPS in scripts/pricing/catalog.py, which turns each into TCGdex's rarities.
  var RARITIES = [["", "Any rarity"], ["base", "Common, Uncommon & Rare"], ["holo", "Holo Rare (and V, VMAX, VSTAR)"], ["double", "Double Rare (ex)"],
    ["ir", "Illustration Rare"], ["ultra", "Ultra Rare & Full Art"], ["sir", "Special Illustration Rare"], ["hyper", "Hyper & Secret Rare"],
    ["shiny", "Shiny, Radiant & Amazing"], ["ace", "ACE SPEC"], ["promo", "Promo"]];
  var labelOf = function (list, k) { return (list.filter(function (x) { return x[0] === k; })[0] || ["", ""])[1]; };
  var optionsHTML = function (list) { return list.map(function (o) { return '<option value="' + o[0] + '">' + esc(o[1]) + "</option>"; }).join(""); };
  var shown = [], total = 0, searching = false, seq = 0, err = "", slow = false, slowTimer = null, hideOwned = false, fx = null;
  var localAdds = {};   // card id -> copies added this visit, until the rebuilt page data counts them
  var main = null, pop = null;   // the Add panel beside the results; the open set picker

  function api(method, path, body) {
    return fetch(path, { method: method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "request failed"); return j; }); });
  }
  var cssq = function (s) { return window.CSS && CSS.escape ? CSS.escape(s) : String(s).replace(/["\\]/g, "\\$&"); };

  // ---- live updates: follow the rebuild a change started, then load the new page data ----
  // Still building this change? On the hosted site an upload's image fill keeps the build "running" for a while after
  // the change itself is in; queued says a change build is still waiting behind it.
  function building(s) { return s.state === "running" && !(s.mode === "images" && !s.queued); }
  function banner() {
    if (!changes) return "";
    var busy = !build || building(build), failed = !busy && !build.ok;
    return '<p class="add-note" role="status">' + changes + " change" + (changes > 1 ? "s" : "") + " saved to your collection file. " +
      (busy ? "Pricing them and updating your pages…" :
        failed ? "Updating your pages failed (" + esc(build.message) + "); " + (window.VB_HOSTED ? "try again in a minute." : "run <code>python3 scripts/build.py</code> to see why.") :
        fresh === "failed" ? 'Your pages were rebuilt but didn\'t load here. <button type="button" class="link" data-reload>Reload to see them</button>' :
        fresh !== "done" ? "Updating your pages…" :
        "Your pages are up to date." + (build.pending ? " " + build.pending + " card" + (build.pending > 1 ? "s show" : " shows") +
          " “price pending”: the price service's limit or an outage stopped the lookup, and the next add or rebuild retries it." : "")) + "</p>";
  }
  function changed() {  // a change was saved: show the banner and follow the rebuild the server started
    changes++; gen++; build = null; fresh = ""; clearTimeout(timer); track();
  }
  function paint() {  // the banner also shows on Set completion, so it's found by attribute
    Array.prototype.forEach.call(document.querySelectorAll("[data-addbanner]"), function (el) { el.innerHTML = banner(); });
  }
  function settle(err) { var w = waiters; waiters = []; w.forEach(function (f) { f(err); }); }
  function track() {
    var g = gen;
    paint();
    api("GET", "/api/build/status").then(function (s) {
      if (g !== gen) return;   // another change came in; its own track() follows the build now
      build = s;
      if (building(s)) { paint(); timer = setTimeout(track, 1500); return; }
      if (!s.ok) { paint(); settle(new Error(s.message || "the page build failed")); return; }
      fresh = "loading"; paint();
      return VB.refreshData().then(function () { if (g === gen) { fresh = "done"; settle(); } },
        function (e) { if (g === gen) { fresh = "failed"; settle(e); } }).then(paint);
    }).catch(function () { if (g === gen) timer = setTimeout(track, 3000); });
  }
  // Resolves once the page shows the latest change (rejects if the build or the reload failed); used by the card page.
  function updated() { return new Promise(function (ok, fail) { waiters.push(function (err) { if (err) fail(err); else ok(); }); }); }

  // ---- what you own, and prices ----
  function setOf(id) { var i = String(id).lastIndexOf("-"); return i > 0 ? id.slice(0, i) : ""; }
  // Copies of this TCGdex card in the collection (rows matched to it by the build), plus any added since the page data loaded.
  function ownedQty(id) {
    var D = VB.D, rows = ((D.ownedDex || {})[setOf(id)] || {})[id] || [];
    return rows.reduce(function (a, i) { return a + ((D.entries[i] || {}).qty || 0); }, 0) + (localAdds[id] || 0);
  }
  // USD as is; a Cardmarket euro price as ~$ at the Wishlist's cached exchange rate (€ until that's known).
  function priceText(p) {
    if (!p) return "";
    if (p.currency === "USD") return money(p.cents);
    var W = VB.wishlist, f = W && fx ? W.formatUsdPrice({ c: p.cents, cur: "EUR", src: p.source }, fx) : null;
    return f ? f.text : "€" + (p.cents / 100).toFixed(2);
  }
  function needFx(list) {
    if (fx || !VB.wishlist || !list.some(function (c) { return c.price && c.price.currency !== "USD"; })) return;
    VB.wishlist.getEurUsdRate().then(function (r) { fx = r; paintResults(); if (main) main.refresh(); });
  }

  // ---- result grid ----
  function artHTML(c) {
    // data-srcs lets the page's image error handler (app.js) swap a picture that fails to load for "No image"
    return c.image ? '<img loading="lazy" src="' + esc(c.image) + '" alt="" data-srcs="' + esc(JSON.stringify([{ u: c.image, s: "db" }])) + '" data-i="0" data-fb-html="No image">'
      : '<span class="noimg">No image</span>';
  }
  // A tile is the card (a button that opens the Add panel) plus, in its top right corner, a heart that puts the card on the
  // Wishlist (any printing) or takes it off, as on Set completion. Two buttons side by side: a button can't hold another.
  function heartHTML(c) {
    var W = VB.wishlist; if (!W) return "";
    var on = W.has(c.id), what = c.name + " (" + c.set + " #" + c.number + ")";
    return '<button type="button" class="ac-wish' + (on ? " on" : "") + '" data-wish="' + esc(c.id) + '" aria-pressed="' + on + '" aria-label="' +
      esc((on ? "Remove " : "Add ") + what + (on ? " from your Wishlist" : " to your Wishlist")) + '" title="' + (on ? "On your Wishlist: click to remove" : "Add to your Wishlist") + '">' +
      W.heartSvg(on) + "</button>";
  }
  function tileHTML(c, on) {
    var own = ownedQty(c.id), pr = priceText(c.price);
    return '<div class="ac-tile' + (on ? " on" : "") + '"><button type="button" class="ac-card" data-pick="' + esc(c.id) + '" aria-pressed="' + on + '" aria-label="' +
      esc(c.name + ", " + c.set + " #" + c.number + (pr ? ", " + pr : "") + (own ? ", you own " + own : "")) + '">' +
      '<span class="ac-art">' + artHTML(c) + (own ? '<span class="ac-own">Own ×' + own + "</span>" : "") + (pr ? '<span class="ac-pr">' + esc(pr) + "</span>" : "") + "</span>" +
      '<span class="ac-n">' + esc(c.name) + '</span><span class="ac-m">' + esc(c.set + " · #" + c.number) + "</span></button>" + heartHTML(c) + "</div>";
  }
  var SKELETON = '<span class="ac-tile sk" aria-hidden="true"><span class="ac-art"></span><i></i><i></i></span>';
  function visible() { return hideOwned && dest === "collection" ? shown.filter(function (c) { return !ownedQty(c.id); }) : shown; }
  function paintResults() {
    var grid = $("addResults"); if (!grid) return;
    var cur = main && main.card(), a = document.activeElement, keep = a && grid.contains(a) ? a.getAttribute("data-pick") : null;
    grid.innerHTML = searching && !shown.length ? new Array(PAGE + 1).join(SKELETON)
      : visible().map(function (c) { return tileHTML(c, !!cur && cur.id === c.id); }).join("");
    if (keep) { var t = grid.querySelector('[data-pick="' + cssq(keep) + '"]'); if (t) t.focus({ preventScroll: true }); }
    paintStatus();
  }
  function paintStatus() {
    var st = $("addStatus"), more = $("acMore"), go = $("acGo"); if (!st) return;
    var byPrice = q.sort === "price_desc" || q.sort === "price_asc";
    var scope = (q.name ? "for “" + q.name + "”" + (q.setName ? " in " + q.setName : "") : "in " + q.setName) + (q.number ? " numbered " + q.number : "") +
      (q.rarity ? " · " + labelOf(RARITIES, q.rarity) : "");
    var order = q.sort === "price_desc" ? "highest price first" : q.sort === "price_asc" ? "lowest price first" :
      q.setId ? "by number" : (q.sort === "oldest" ? "oldest" : "newest") + " sets first";
    if (err) st.textContent = err;
    else if (searching && !shown.length) st.innerHTML = '<span class="ac-spin" aria-hidden="true"></span>Searching TCGdex ' + esc(scope) + "…" +
      (!slow ? "" : byPrice ? " Sorting by price gets every card's price first, which takes a few seconds the first time." : " The first search can take a few seconds; after that it's quick.");
    else if (!q.name && !q.setId) st.textContent = "Type a card name, or pick a set to see every card in it.";
    else if (!total) st.textContent = "No cards " + scope + ".";
    else {
      var hidden = shown.length - visible().length;
      st.textContent = total.toLocaleString("en-US") + " card" + (total === 1 ? "" : "s") + " " + scope + " · " + order + (hidden ? " · " + hidden + " you own hidden" : "");
    }
    more.innerHTML = !err && shown.length && shown.length < total ? '<button type="button" class="ac-more" data-more' + (searching ? " disabled" : "") + ">" +
      (searching ? "Loading…" : "Show more · " + shown.length + " of " + total.toLocaleString("en-US") + " shown") + "</button>" : "";
    if (go) { go.disabled = searching; go.textContent = searching ? "Searching…" : "Search"; }
  }
  function readForm() {
    var f = $("addForm"); if (!f) return;
    q.name = f.elements.q.value.trim(); q.number = f.elements.number.value.trim(); q.rarity = f.elements.rarity.value;
    q.sort = SORTS.some(function (o) { return o[0] === f.elements.sort.value; }) ? f.elements.sort.value : "newest";
    if (q.name.length < 2 && q.setId) q.name = "";   // a set alone lists all its cards
  }
  function search(offset) {
    if (!offset) readForm();
    if (q.name.length < 2 && !q.setId) { err = "Type at least two letters of a card name, or pick a set to see every card in it."; shown = []; total = 0; paintResults(); return; }
    var my = ++seq; searching = true; err = "";
    if (!offset) {
      shown = []; total = 0; if (main) main.close(true);
      slow = false; clearTimeout(slowTimer);
      slowTimer = setTimeout(function () { if (my === seq && searching) { slow = true; paintStatus(); } }, 1500);
    }
    paintResults();
    var qs = "q=" + encodeURIComponent(q.name) + "&setId=" + encodeURIComponent(q.setId) + "&number=" + encodeURIComponent(q.number) +
      "&sort=" + q.sort + "&rarity=" + encodeURIComponent(q.rarity) + "&offset=" + offset + "&limit=" + PAGE;
    api("GET", "/api/catalog/search?" + qs).then(function (out) {
      if (my !== seq) return;
      shown = shown.concat(out.results); total = out.total; needFx(out.results);
    }, function (e) { if (my === seq) err = e.message.charAt(0).toUpperCase() + e.message.slice(1) + (/[.!?]$/.test(e.message) ? "" : "."); }).then(function () {
      if (my !== seq) return;
      searching = false; slow = false; clearTimeout(slowTimer); paintResults();
    });
  }

  // ---- set picker: your sets first (with how much of each you own), then every other set, newest first ----
  function setsList() { return (VB.D.dexSets || []).filter(function (s) { return !POCKET.test(s.serie || ""); }); }
  function pickerRows(filter) {
    var f = filter.trim().toLowerCase(), owned = VB.D.ownedDex || {};
    var list = setsList().filter(function (s) { return !f || (s.name + " " + (s.serie || "") + " " + s.id).toLowerCase().indexOf(f) >= 0; });
    var row = function (s, mine) {
      var have = mine ? Object.keys(owned[s.id]).length : 0, tot = s.official || s.total || 0;
      return '<button type="button" role="option" data-set="' + esc(s.id) + '" data-name="' + esc(s.name) + '" aria-selected="' + (q.setId === s.id) + '"><span class="n">' + esc(s.name) + "</span>" +
        (mine ? '<span class="m">you own ' + have + (tot ? " of " + tot : "") + '</span><span class="bar" aria-hidden="true"><i style="width:' + (tot ? Math.min(100, Math.round(100 * have / tot)) : 0) + '%"></i></span>'
          : '<span class="m">' + esc(s.serie || "") + "</span>") + "</button>";
    };
    var mine = list.filter(function (s) { return owned[s.id]; }), rest = list.filter(function (s) { return !owned[s.id]; });
    return (f ? "" : '<button type="button" role="option" data-set="" data-name="" aria-selected="' + !q.setId + '"><span class="n">Any set</span></button>') +
      (mine.length ? '<div class="ac-pop-h">Your sets · newest first</div>' + mine.map(function (s) { return row(s, true); }).join("") : "") +
      (rest.length ? '<div class="ac-pop-h">' + (mine.length ? "More sets" : "Sets") + " · newest first</div>" + rest.map(function (s) { return row(s, false); }).join("") : "") +
      (mine.length || rest.length ? "" : '<p class="ac-pop-none">No set matches “' + esc(filter) + "”.</p>");
  }
  function paintSetBtn() {
    var b = $("acSet"); if (b) b.innerHTML = '<span>Set</span><b>' + esc(q.setName || "Any set") + '</b><span aria-hidden="true">▾</span>';
  }
  function openPicker() {
    var wrap = view.querySelector(".ac-setwrap"); if (!wrap) return;
    pop = document.createElement("div"); pop.className = "ac-pop"; pop.setAttribute("role", "dialog"); pop.setAttribute("aria-label", "Choose a set");
    pop.innerHTML = '<label class="ac-pop-q"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/></svg>' +
      '<input id="acSetQ" type="search" placeholder="Search ' + setsList().length + ' sets: name or series" aria-label="Find a set" autocomplete="off"></label>' +
      '<div class="ac-pop-list" role="listbox" aria-label="Sets">' + pickerRows("") + "</div>";
    wrap.appendChild(pop); $("acSet").setAttribute("aria-expanded", "true");
    $("acSetQ").focus();
  }
  function closePicker(refocus) {
    if (!pop) return;
    pop.remove(); pop = null;
    var b = $("acSet"); if (b) { b.setAttribute("aria-expanded", "false"); if (refocus) b.focus(); }
  }
  function chooseSet(id, name) {
    q.setId = id; q.setName = name; closePicker(true); paintSetBtn();
    var f = $("addForm"); if (!f) return;
    if (id || f.elements.q.value.trim().length >= 2) search(0);   // a set alone lists all its cards
    else { readForm(); shown = []; total = 0; err = ""; seq++; searching = false; paintResults(); }
  }

  // ---- the Add panel: one card's printing, condition, quantity and notes; also the quick-add dialog ----
  var HEART = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M12 20.5s-7.5-4.7-9.2-9.1C1.6 8.2 3.6 4.5 7.3 4.5c2.1 0 3.6 1.1 4.7 2.7 1.1-1.6 2.6-2.7 4.7-2.7 3.7 0 5.7 3.7 4.5 6.9-1.7 4.4-9.2 9.1-9.2 9.1z"/></svg>';
  function wishItem(c, printing) {
    return { id: c.id, name: c.name, setId: setOf(c.id), setName: c.set || "", number: c.number || "", image: c.image || "", printing: printing || "", tcgplayerId: c.tcgplayerId || "" };
  }
  function panelHTML(st) {   // (TCGdex gives some cards the rarity "None": left out)
    var c = st.card, own = ownedQty(c.id), pr = c.price, wishMode = st.dest === "wishlist", W = VB.wishlist, onWish = !!(W && W.has(c.id));
    var prints = wishMode ? [{ key: "", label: "Any printing" }].concat(c.printings) : c.printings;
    var acts = wishMode
      ? '<button type="button" class="ac-add" data-p-wish>' + (onWish ? "On your Wishlist ✓ · remove" : "Add to Wishlist") + "</button>"
      : '<button type="button" class="ac-add" data-p-add' + (st.busy ? " disabled" : "") + ">" + (st.busy ? "Adding…" : "Add " + st.qty + " to collection") + "</button>" +
        (W ? '<button type="button" class="ac-heart" data-p-wish aria-pressed="' + onWish + '" aria-label="' + (onWish ? "Remove from Wishlist" : "Add to Wishlist") + '">' + HEART + "</button>" : "");
    return '<div class="ac-top"><span class="ac-art" aria-hidden="true">' + artHTML(c) + '</span><div class="ac-ti"><h2>' + esc(c.name) + "</h2><p>" + esc(c.set + " · #" + c.number) + "</p>" +
      (c.rarity && c.rarity !== "None" ? '<p class="ac-rar">' + esc(c.rarity) + "</p>" : "") + '</div><button type="button" class="ac-x" data-p-close aria-label="Close">×</button></div>' +
      (pr ? '<div class="ac-price"><b>' + esc(priceText(pr)) + "</b><span>" + esc(pr.source + (pr.currency === "USD" ? "" : " €" + (pr.cents / 100).toFixed(2))) + ", from TCGdex</span></div>"
        : '<p class="ac-rar">TCGdex has no price for this card yet.</p>') +
      (own ? '<p class="ac-ownnote">You own <b>' + own + "</b>." + (wishMode ? "" : " Adding more stacks with the copies you have.") + "</p>" : "") +
      '<div class="ac-f"><span>Printing</span><div class="ac-pills" role="group" aria-label="Printing">' + prints.map(function (p, i) {
        return '<button type="button" data-p-print="' + i + '" aria-pressed="' + (i === st.print) + '">' + esc(p.label) + "</button>";
      }).join("") + "</div></div>" +
      (wishMode ? '<p class="ac-rar">Wishlist cards are priced as Near Mint, from TCGdex. Adding one doesn\'t change your collection.</p>'
        : '<div class="ac-f"><span>Condition · ' + esc(WEAR[st.cond]) + '</span><div class="ac-pills ac-conds" role="group" aria-label="Condition">' + CONDS.map(function (k) {
            return '<button type="button" data-p-cond="' + k[0] + '" aria-pressed="' + (k[0] === st.cond) + '" title="' + k[1] + '">' + k[0] + "</button>";
          }).join("") + "</div></div>" +
          '<div class="ac-qty"><span>Quantity</span><div class="ac-step"><button type="button" data-p-qty="-1" aria-label="One fewer"' + (st.qty <= 1 ? " disabled" : "") + ">−</button>" +
          '<b aria-live="polite">' + st.qty + '</b><button type="button" data-p-qty="1" aria-label="One more">+</button></div></div>' +
          '<label class="ac-f ac-notes"><span>Notes (optional)</span><input data-p-notes maxlength="200" placeholder="e.g. corner whitening" autocomplete="off" value="' + esc(st.notes) + '"></label>') +
      '<div class="ac-acts">' + acts + '</div><p class="ac-msg' + (st.err ? " err" : "") + '" role="status">' + esc(st.msg) + "</p>";
  }
  // o: back (a backdrop shown with the panel), empty (HTML with no card), onAdded(cardId, result), onClose(cardId)
  function makePanel(host, o) {
    var st = null;
    function draw() {
      var a = document.activeElement, at = null;
      if (a && host.contains(a)) ["data-p-print", "data-p-cond", "data-p-qty", "data-p-add", "data-p-wish", "data-p-notes"].some(function (k) { return a.hasAttribute(k) && (at = [k, a.getAttribute(k)]); });
      host.classList.toggle("open", !!st); if (o.back) o.back.classList.toggle("open", !!st);
      host.innerHTML = st ? panelHTML(st) : o.empty || "";
      if (at) { var b = host.querySelector("[" + at[0] + '="' + cssq(at[1]) + '"]') || host.querySelector("[" + at[0] + "]"); if (b && !b.disabled) b.focus({ preventScroll: true }); }
    }
    function close(quiet) { if (!st) return; var id = st.card.id; st = null; draw(); if (o.onClose && !quiet) o.onClose(id); }
    function add() {
      if (!st || st.busy) return;
      var s = st, c = s.card, p = c.printings[s.print] || c.printings[0];
      s.busy = true; s.msg = ""; s.err = false; draw();
      api("POST", "/api/collection/entries", { cardId: c.id, printing: p.key, condition: s.cond, qty: s.qty, notes: s.notes })
        .then(function (r) {
          changed(); localAdds[c.id] = (localAdds[c.id] || 0) + (r.qty || s.qty);
          s.msg = "Added ×" + r.qty + " " + r.condition + " · " + r.printing + "."; s.qty = 1; s.notes = "";
          paintResults();
          if (o.onAdded) o.onAdded(c.id, r);
        }, function (e) { s.msg = e.message; s.err = true; })
        .then(function () { s.busy = false; if (st === s) draw(); });
    }
    function wish() {
      var W = VB.wishlist; if (!st || !W) return;
      var c = st.card, prints = st.dest === "wishlist" ? [{ label: "" }].concat(c.printings) : [];
      var on = W.toggle(wishItem(c, (prints[st.print] || {}).label));
      st.msg = on ? "Added to your Wishlist." : "Removed from your Wishlist."; st.err = false; draw();
      if (o.onWish) o.onWish();   // the tile's heart shows it too
    }
    host.addEventListener("click", function (ev) {
      var t = ev.target, b; if (!st) return;
      if ((b = t.closest("[data-p-print]"))) { st.print = +b.getAttribute("data-p-print"); draw(); }
      else if ((b = t.closest("[data-p-cond]"))) { st.cond = b.getAttribute("data-p-cond"); draw(); }
      else if ((b = t.closest("[data-p-qty]"))) { st.qty = Math.max(1, Math.min(999, st.qty + +b.getAttribute("data-p-qty"))); draw(); }
      else if (t.closest("[data-p-close]")) close();
      else if (t.closest("[data-p-wish]")) wish();
      else if (t.closest("[data-p-add]")) add();
    });
    host.addEventListener("input", function (ev) { if (st && ev.target.hasAttribute("data-p-notes")) st.notes = ev.target.value; });
    host.addEventListener("keydown", function (ev) {
      if (!st) return;
      if (ev.key === "Escape") { ev.stopPropagation(); close(); }
      else if (ev.key === "Enter" && ev.target.hasAttribute("data-p-notes")) { ev.preventDefault(); add(); }
    });
    draw();
    return {
      open: function (card, d) {
        st = { card: card, dest: d, print: 0, cond: "NM", qty: 1, notes: "", msg: "", err: false, busy: false }; draw();
        var f = host.querySelector("[data-p-print]"); if (f) f.focus({ preventScroll: true });
      },
      close: close,
      card: function () { return st && st.card; },
      setDest: function (d) { if (st) { st.dest = d; st.print = 0; st.msg = ""; draw(); } },
      refresh: function () { var a = document.activeElement; if (st && !(a && host.contains(a) && a.hasAttribute("data-p-notes"))) draw(); }
    };
  }

  // ---- the tab ----
  function destSubl() {
    return dest === "wishlist"
      ? "Search the card database and add cards straight to your Wishlist (assumes NM, no collection rebuild)."
      : "Find a card, pick how many and in what condition, and it joins your binder.";
  }
  function syncDestUI() {
    var sub = $("addSubl"); if (sub) sub.textContent = destSubl();
    Array.prototype.forEach.call(view.querySelectorAll("[data-dest]"), function (b) {
      var on = b.getAttribute("data-dest") === dest;
      b.classList.toggle("on", on); b.setAttribute("aria-pressed", on);
    });
    var h = $("acHide"); if (h) h.hidden = dest !== "collection";
    if (main) main.setDest(dest);
    paintResults();
  }
  function show() {
    if (drawn !== up) shell();
    else syncDestUI();
    if (pendingQ && up && $("addForm")) {
      var f = $("addForm");
      f.elements.q.value = pendingQ; f.elements.number.value = ""; pendingQ = "";
      q.setId = ""; q.setName = ""; paintSetBtn();
      search(0);
    }
  }
  var SEARCH_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/></svg>';
  function shell() {
    drawn = up; closePicker(false);
    view.innerHTML = '<section class="add"><div class="add-head"><div><h1 class="title">Add cards</h1><p class="subl" id="addSubl">' + esc(destSubl()) + '</p></div>' +
      '<span class="seg add-dest" role="group" aria-label="Add to">' +
      '<button type="button" data-dest="collection" class="' + (dest === "collection" ? "on" : "") + '" aria-pressed="' + (dest === "collection") + '">Collection</button>' +
      '<button type="button" data-dest="wishlist" class="' + (dest === "wishlist" ? "on" : "") + '" aria-pressed="' + (dest === "wishlist") + '">Wishlist</button></span></div>' +
      (up ? '<form id="addForm" class="ac-search" role="search">' +
        '<label class="ac-q">' + SEARCH_ICON + '<input name="q" type="search" placeholder="Card name, e.g. Pikachu" aria-label="Card name" autocomplete="off"></label>' +
        '<div class="ac-setwrap"><button type="button" class="ac-pill" id="acSet" aria-haspopup="dialog" aria-expanded="false"></button></div>' +
        '<label class="ac-num"><span aria-hidden="true">#</span><input name="number" placeholder="Number" aria-label="Card number" autocomplete="off"></label>' +
        '<button type="submit" class="ac-go" id="acGo">Search</button>' +
        '<div class="ac-tools"><label class="ac-sort"><span>Sort</span><select name="sort" aria-label="Sort">' + optionsHTML(SORTS) + "</select></label>" +
        '<label class="ac-sort"><span>Rarity</span><select name="rarity" aria-label="Rarity">' + optionsHTML(RARITIES) + "</select></label>" +
        '<button type="button" class="ac-toggle" id="acHide" aria-pressed="' + hideOwned + '"' + (dest === "collection" ? "" : " hidden") + ">Hide cards I own</button></div></form>" +
        '<div data-addbanner>' + banner() + "</div>" +
        '<div class="ac-body"><div class="ac-results"><p id="addStatus" class="add-status" role="status"></p><div id="addResults" class="ac-grid"></div><div id="acMore"></div></div>' +
        '<aside class="ac-panel" id="acPanel" aria-label="Add this card"></aside></div><div class="ac-back" id="acBack"></div>'
        : '<div class="empty-msg"><p>Adding cards needs the local server. Run <code>python3 scripts/serve.py</code> and open <code>http://127.0.0.1:8123</code>.</p></div>') +
      "</section>";
    if (!up) { main = null; return; }
    var f = $("addForm");
    f.elements.q.value = q.name; f.elements.number.value = q.number; f.elements.sort.value = q.sort; f.elements.rarity.value = q.rarity;
    main = makePanel($("acPanel"), { back: $("acBack"), empty: '<p class="ac-empty">Pick a card to choose its printing and condition, then add it.</p>',
      onWish: paintResults,
      onClose: function (id) {
        paintResults();
        var t = $("addResults").querySelector('[data-pick="' + cssq(id) + '"]'); if (t) t.focus({ preventScroll: true });
      } });
    $("acBack").addEventListener("click", function () { main.close(); });
    paintSetBtn(); paintResults();
  }
  if (view) {
    view.addEventListener("submit", function (ev) { if (ev.target.id === "addForm") { ev.preventDefault(); closePicker(false); search(0); } });
    view.addEventListener("change", function (ev) {
      if ((ev.target.name === "sort" || ev.target.name === "rarity") && ev.target.form && ev.target.form.id === "addForm" &&
        ($("addForm").elements.q.value.trim().length >= 2 || q.setId)) search(0);
    });
    view.addEventListener("input", function (ev) {
      if (ev.target.id === "acSetQ" && pop) pop.querySelector(".ac-pop-list").innerHTML = pickerRows(ev.target.value);
    });
    view.addEventListener("click", function (ev) {
      var t = ev.target, b;
      if ((b = t.closest("[data-dest]"))) { dest = b.getAttribute("data-dest") === "wishlist" ? "wishlist" : "collection"; syncDestUI(); return; }
      if (t.closest("#acSet")) { if (pop) closePicker(true); else openPicker(); return; }
      if ((b = t.closest("[data-set]"))) { chooseSet(b.getAttribute("data-set"), b.getAttribute("data-name")); return; }
      if ((b = t.closest("[data-wish]")) && VB.wishlist) {   // a tile's heart: Wishlist on or off, without opening the card
        var wid = b.getAttribute("data-wish"), wc = shown.filter(function (x) { return x.id === wid; })[0];
        if (!wc) return;
        VB.wishlist.toggle(wishItem(wc, ""));
        b.outerHTML = heartHTML(wc);
        var nb = view.querySelector('[data-wish="' + cssq(wid) + '"]'); if (nb) nb.focus({ preventScroll: true });
        if (main && main.card() && main.card().id === wid) main.refresh();   // the open panel's heart too
        return;
      }
      if ((b = t.closest("[data-pick]")) && main) {
        var id = b.getAttribute("data-pick"), c = shown.filter(function (x) { return x.id === id; })[0];
        if (c) { main.open(c, dest); paintResults(); }
        return;
      }
      if (t.closest("[data-more]")) { search(shown.length); return; }
      if ((b = t.closest("#acHide"))) { hideOwned = !hideOwned; b.setAttribute("aria-pressed", hideOwned); paintResults(); }
    });
    view.addEventListener("keydown", function (ev) {
      if (!pop || !pop.contains(ev.target)) return;
      if (ev.key === "Escape") { ev.stopPropagation(); closePicker(true); return; }
      if (ev.key === "Enter" && ev.target.id === "acSetQ") {   // not the card search: pick the first set that matches
        ev.preventDefault();
        var first = pop.querySelector("[data-set]"); if (first) chooseSet(first.getAttribute("data-set"), first.getAttribute("data-name"));
        return;
      }
      if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
      var opts = Array.prototype.slice.call(pop.querySelectorAll("[data-set]")), i = opts.indexOf(document.activeElement);
      if (!opts.length) return;
      ev.preventDefault();
      opts[ev.key === "ArrowDown" ? Math.min(opts.length - 1, i + 1) : Math.max(0, i - 1)].focus();
    });
  }
  document.addEventListener("click", function (ev) {   // a click anywhere else closes the set picker
    if (pop && !pop.contains(ev.target) && !ev.target.closest("#acSet")) closePicker(false);
  });
  document.addEventListener("click", function (ev) { if (ev.target.closest("[data-reload]")) location.reload(); });
  VB.onData(function () {   // the rebuilt page data counts what was added here now
    localAdds = {};
    if (up && view && !view.hidden) { paintResults(); if (main) main.refresh(); }
  });

  // ---- quick add: the Add panel in a dialog, for a card whose id is known (Set completion's + buttons) ----
  var qa = null;
  function closeQuick() {
    if (!qa) return;
    var o = qa.opener; qa.el.remove(); qa = null;
    if (o && document.contains(o)) o.focus();
  }
  function quickAdd(cardId, onAdded, opener) {
    closeQuick();
    var el = document.createElement("div"); el.className = "qa-back";
    el.innerHTML = '<div class="qa" role="dialog" aria-modal="true" aria-label="Add this card to your collection"><button type="button" class="qa-x" aria-label="Close">×</button>' +
      '<div class="qa-body ac-panel ac-dlg"><p class="add-status">Loading card…</p></div></div>';
    document.body.appendChild(el); qa = { el: el, opener: opener };
    var body = el.querySelector(".qa-body"), x = el.querySelector(".qa-x");
    var panel = null;
    x.focus();
    el.addEventListener("click", function (ev) { if (ev.target === el || ev.target.closest(".qa-x")) closeQuick(); });
    el.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") { ev.stopPropagation(); return closeQuick(); }
      if (ev.key !== "Tab") return;
      var t = Array.prototype.filter.call(el.querySelectorAll("button,select,input,a[href]"), function (n) { return !n.disabled; });
      if (!t.length) return;
      var first = t[0], last = t[t.length - 1];
      if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
      else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
    });
    api("GET", "/api/catalog/card?id=" + encodeURIComponent(cardId)).then(function (c) {
      if (!qa || qa.el !== el) return;
      needFx([c]);
      panel = makePanel(body, { onAdded: function (id, r) { closeQuick(); if (onAdded) onAdded(id, r); }, onClose: closeQuick });
      panel.open(c, "collection");
    }).catch(function (e) { if (qa && qa.el === el) body.innerHTML = '<p class="add-status">' + esc(e.message) + "</p>"; });
  }

  // ---- edit / remove, used by the card page (card.js) ----
  function patch(key, body) { return api("PATCH", "/api/collection/entries/" + encodeURIComponent(key), body).then(function (r) { changed(); return r; }); }
  function remove(key) { return api("DELETE", "/api/collection/entries/" + encodeURIComponent(key)).then(function (r) { changed(); return r; }); }

  function openAdd(targetDest, prefill) {
    dest = targetDest === "wishlist" ? "wishlist" : "collection";
    pendingQ = prefill ? String(prefill).trim() : "";
    VB.go("add");
  }
  VB.manage = { up: function () { return up; }, save: patch, remove: remove, quickAdd: quickAdd, openAdd: openAdd, banner: banner, paint: paint, updated: updated };
  VB.registerTab("add", "addView", show, "add");
  api("GET", "/api/health").then(function () { up = true; }).catch(function () {}).then(function () {
    if (!view.hidden) show();
    if (up && VB.cardRender && !$("cardView").hidden) VB.cardRender();  // the card page drew before we knew editing works
    if (up && VB.completion && !$("completionView").hidden) VB.completion.render();  // same for the + buttons
  });
})();
