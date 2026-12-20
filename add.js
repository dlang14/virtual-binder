// Add cards: search TCGdex, pick printing, condition and quantity, save to data/collection.csv through scripts/serve.py.
// Also gives the card page its save / remove calls. Needs the local server; on a plain file:// page it says so.
// The server prices and rebuilds the page data after each change; the banner follows that build, then offers a reload.
(function () {
  "use strict";
  var VB = window.VB; if (!VB) return; // no binder-data.js yet
  var $ = VB.$, esc = VB.esc;
  var CONDS = [["NM", "Near Mint"], ["LP", "Lightly Played"], ["MP", "Moderately Played"], ["HP", "Heavily Played"], ["DMG", "Damaged"]];
  var view = $("addView"), up = false, drawn = null, changes = 0, shown = [], build = null, timer = null;

  function api(method, path, body) {
    return fetch(path, { method: method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "request failed"); return j; }); });
  }
  function condOptions(sel) {
    return (sel ? "" : '<option value="" selected>?</option>') + CONDS.map(function (c) {
      return '<option value="' + c[0] + '"' + (c[0] === sel ? " selected" : "") + ">" + c[0] + " · " + c[1] + "</option>";
    }).join("");
  }
  function banner() {
    if (!changes) return "";
    var busy = !build || build.state === "running", done = !busy && build.ok;
    return '<p class="add-note" role="status">' + changes + " change" + (changes > 1 ? "s" : "") + " saved to your collection file. " +
      (busy ? "Pricing them and updating your pages…" :
        !done ? "Updating your pages failed (" + esc(build.message) + "); " + (window.VB_HOSTED ? "try again in a minute." : "run <code>python3 scripts/build.py</code> to see why.") :
        "Your pages are up to date." + (build.pending ? " " + build.pending + " card" + (build.pending > 1 ? "s show" : " shows") +
          " “price pending”: the price service's limit or an outage stopped the lookup, and the next add or rebuild retries it." : "")) +
      (done ? ' <button type="button" class="link" data-reload>Reload to see it</button>' : "") + "</p>";
  }
  function changed() {  // a change was saved: show the banner and follow the rebuild the server started
    changes++; build = null; clearTimeout(timer); track();
  }
  function paint() {  // the banner also shows on Set completion, so it's found by attribute
    Array.prototype.forEach.call(document.querySelectorAll("[data-addbanner]"), function (el) { el.innerHTML = banner(); });
  }
  function track() {
    paint();
    api("GET", "/api/build/status").then(function (s) {
      build = s;
      paint();
      if (s.state === "running") timer = setTimeout(track, 1500);
    }).catch(function () { timer = setTimeout(track, 3000); });
  }
  function show() { if (drawn !== up) shell(); }  // keep the search results when you come back to the tab
  function shell() {
    drawn = up;
    view.innerHTML = '<section class="add"><h1 class="title">Add cards</h1><p class="subl">Search the card database, pick the printing, condition and quantity, and add it to your collection.</p>' +
      (up ? '<form id="addForm" class="add-form"><label>Card name<input name="q" required minlength="2" placeholder="e.g. Pikachu" autocomplete="off"></label>' +
        '<label>Set (optional)<input name="set" placeholder="e.g. Base Set" autocomplete="off"></label>' +
        '<label>Number (optional)<input name="number" placeholder="e.g. 58" autocomplete="off"></label><button type="submit">Search</button></form>' +
        '<div data-addbanner>' + banner() + '</div><div id="addStatus" class="add-status"></div><div id="addResults" class="add-grid"></div>'
        : '<div class="empty-msg"><p>Adding cards needs the local server. Run <code>python3 scripts/serve.py</code> and open <code>http://127.0.0.1:8123</code>.</p></div>') +
      "</section>";
    if (up) $("addForm").addEventListener("submit", function (ev) { ev.preventDefault(); search(0); });
  }
  function search(offset) {
    var f = $("addForm"), qs = ["q", "set", "number"].map(function (k) { return k + "=" + encodeURIComponent(f.elements[k].value); }).join("&");
    if (!offset) { shown = []; $("addResults").innerHTML = ""; }
    var f0 = function (k) { return f.elements[k].value.trim(); };
    var scope = "“" + f0("q") + "”" + (f0("set") ? " in a set matching “" + f0("set") + "”" : "") + (f0("number") ? " with number " + f0("number") : "");
    $("addStatus").textContent = "Searching…";
    api("GET", "/api/catalog/search?" + qs + "&offset=" + offset).then(function (out) {
      shown = shown.concat(out.results);
      $("addResults").insertAdjacentHTML("beforeend", out.results.map(resultHTML).join(""));
      $("addStatus").innerHTML = !out.total ? "No matches for " + esc(scope) + "." : "Showing " + shown.length + " of " + out.total + " for " + esc(scope) +
        (shown.length < out.total ? ' · add a set or number to narrow it, or <button type="button" class="link" id="more">show more</button>' : "");
      if ($("more")) $("more").addEventListener("click", function () { search(shown.length); });
    }).catch(function (e) { $("addStatus").textContent = e.message; });
  }
  function resultHTML(c) {
    return '<div class="add-card" data-id="' + esc(c.id) + '">' +
      // data-srcs lets the page's image error handler (app.js) swap a picture that fails to load for "No image"
      (c.image ? '<img loading="lazy" src="' + esc(c.image) + '" alt="' + esc(c.name) + '" data-srcs="' + esc(JSON.stringify([{ u: c.image, s: "db" }])) +
        '" data-i="0" data-fb-html="No image">' : '<div class="noimg">No image</div>') +
      "<div><h3>" + esc(c.name) + "</h3><div class=\"meta\">" + esc(c.set) + " · #" + esc(c.number) + (c.rarity ? " · " + esc(c.rarity) : "") + "</div>" +
      '<div class="meta">' + (c.tcgplayerId ? "TCGplayer ID " + esc(c.tcgplayerId) : "No TCGplayer ID in TCGdex yet; the build will look for one") + "</div>" +
      '<div class="add-ctl"><select aria-label="Printing" data-f="printing">' + c.printings.map(function (p) {
        return '<option value="' + esc(p.key) + '">' + esc(p.label) + "</option>"; }).join("") + '</select>' +
      '<select aria-label="Condition" data-f="condition">' + condOptions("NM") + '</select><input type="number" aria-label="Quantity" data-f="qty" min="1" max="999" value="1">' +
      '<input type="text" aria-label="Notes" data-f="notes" placeholder="Notes (optional)" maxlength="200"><button type="button" data-add>Add</button></div>' +
      '<div class="add-msg" role="status"></div></div></div>';
  }
  function added(card, r) { changed(); card.querySelector(".add-msg").textContent = "Added ×" + r.qty + " " + r.condition + " · " + r.printing + "."; }

  function submit(b, done) {
    var card = b.closest(".add-card"), f = function (n) { return card.querySelector('[data-f="' + n + '"]').value; }, msg = card.querySelector(".add-msg");
    b.disabled = true;
    api("POST", "/api/collection/entries", { cardId: card.getAttribute("data-id"), printing: f("printing"), condition: f("condition"), qty: parseInt(f("qty"), 10), notes: f("notes") })
      .then(function (r) { added(card, r); if (done) done(card.getAttribute("data-id"), r); })
      .catch(function (e) { msg.textContent = e.message; })
      .then(function () { b.disabled = false; });
  }
  document.addEventListener("click", function (ev) { if (ev.target.closest("[data-reload]")) location.reload(); });
  if (view) view.addEventListener("click", function (ev) {
    var b = ev.target.closest("button[data-add]"); if (b) submit(b);
  });

  // ---- quick add: the same printing / condition / quantity / notes form as Add cards, in a dialog, for a card whose id is known ----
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
      '<div class="qa-body"><p class="add-status">Loading card…</p></div></div>';
    document.body.appendChild(el); qa = { el: el, opener: opener };
    var body = el.querySelector(".qa-body"); el.querySelector(".qa-x").focus();
    el.addEventListener("click", function (ev) {
      if (ev.target === el || ev.target.closest(".qa-x")) return closeQuick();
      var b = ev.target.closest("button[data-add]");
      if (b) submit(b, function (id, r) { closeQuick(); if (onAdded) onAdded(id, r); });
    });
    el.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") { ev.stopPropagation(); return closeQuick(); }
      if (ev.key !== "Tab") return;
      var t = Array.prototype.filter.call(el.querySelectorAll("button,select,input,a[href]"), function (x) { return !x.disabled; });
      if (!t.length) return;
      var first = t[0], last = t[t.length - 1];
      if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
      else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
    });
    api("GET", "/api/catalog/card?id=" + encodeURIComponent(cardId)).then(function (c) {
      if (qa && qa.el === el) { body.innerHTML = resultHTML(c); var s = body.querySelector("select"); if (s) s.focus(); }
    }).catch(function (e) { if (qa && qa.el === el) body.innerHTML = '<p class="add-status">' + esc(e.message) + "</p>"; });
  }

  // ---- edit / remove, used by the card page (card.js) ----
  function patch(key, body) { return api("PATCH", "/api/collection/entries/" + encodeURIComponent(key), body).then(function (r) { changed(); return r; }); }
  function remove(key) { return api("DELETE", "/api/collection/entries/" + encodeURIComponent(key)).then(function (r) { changed(); return r; }); }

  VB.manage = { up: function () { return up; }, save: patch, remove: remove, quickAdd: quickAdd, banner: banner, paint: paint };
  VB.registerTab("add", "addView", show, "add");
  api("GET", "/api/health").then(function () { up = true; }).catch(function () {}).then(function () {
    if (!view.hidden) show();
    if (up && VB.cardRender && !$("cardView").hidden) VB.cardRender();  // the card page drew before we knew editing works
    if (up && VB.completion && !$("completionView").hidden) VB.completion.render();  // same for the + buttons
  });
})();
