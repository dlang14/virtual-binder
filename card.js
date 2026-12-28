// Card page (#card/<pocket key>): the card on its binder page, its market price, your copies (edit through
// the local server or the hosted API), and where else it appears. A price chart only shows when the build has
// per-card daily prices (D.history.perCard); the change shown is against the previous snapshot.
(function () {
  "use strict";
  var VB = window.VB; if (!VB) return;
  var D = VB.D, $ = VB.$, esc = VB.esc, money = VB.money, H = D.history, DEX = VB.DEX;
  var CONDS = [["NM", "Near Mint"], ["LP", "Lightly Played"], ["MP", "Moderately Played"], ["HP", "Heavily Played"], ["DMG", "Damaged"]];
  var curKey = null, msg = "", last = null;   // last: the set and name of the card shown, for the page left after removing it

  function neighbors(p) {
    var list = VB.pockets.filter(function (x) { return x.set === p.set; }).sort(function (a, b) { return (a.order - b.order) || (b.unitCents - a.unitCents); });
    var i = list.indexOf(p);
    return { prev: i > 0 ? list[i - 1] : null, next: i >= 0 && i < list.length - 1 ? list[i + 1] : null };
  }
  function prevSnapshot() {
    if (!H || !H.prev) return null;
    var was = (H.series || []).filter(function (x) { return x.date === H.prev.date; })[0], now = (H.series || []).filter(function (x) { return x.date === H.current; })[0];
    return { date: H.prev.date, items: H.prev.items, switched: !!(was && now && was.basis !== now.basis) };
  }
  function series(p) {
    var PC = H && H.perCard, ck = p.rows[0] && p.rows[0].ck, pts = [];
    if (!PC || !ck || !PC.cards[ck]) return pts;
    PC.dates.forEach(function (d, i) { var u = PC.cards[ck][i]; if (u != null) pts.push({ date: d, y: u }); });
    return pts;
  }
  // Range and the change over 1, 7 and 30 days, from the daily prices.
  function historyLine(pts) {
    var last = pts[pts.length - 1], ys = pts.map(function (x) { return x.y; });
    var chg = [1, 7, 30].map(function (n) {
      var cut = Date.parse(last.date + "T12:00:00") - n * 86400e3, base = null;
      pts.forEach(function (x) { if (Date.parse(x.date + "T12:00:00") <= cut) base = x; });
      if (!base) return "";
      var d = last.y - base.y;
      return '<span class="' + (d > 0 ? "up" : d < 0 ? "down" : "") + '">' + n + "d " + (d >= 0 ? "+" : "−") + money(Math.abs(d)) + "</span>";
    }).filter(Boolean).join(" · ");
    return '<div class="muted">' + money(Math.min.apply(null, ys)) + "–" + money(Math.max.apply(null, ys)) + " · " + pts.length + " daily prices" + (chg ? " · " + chg : "") + "</div>";
  }
  function priceBox(p) {
    var e = p.rows[0], pr = e.price || {}, ps = prevSnapshot(), was = ps && ps.items[e.key];
    var cond = p.graded ? p.grade : (VB.WEAR[pr.cond] || pr.cond || "Near Mint");
    var change = "";
    if (was && was.u != null) {
      var d = e.unitCents - was.u;
      change = '<span class="chg ' + (d > 0 ? "up" : d < 0 ? "down" : "") + '">' + (d > 0 ? "▲ " : d < 0 ? "▼ " : "") + (d ? money(Math.abs(d)) : "No change") +
        (was.u && d ? " (" + Math.abs(Math.round(d / was.u * 100)) + "%)" : "") + " since " + esc(VB.fmtDate(ps.date)) + (ps.switched ? " · price source changed then" : "") + "</span>";
    }
    var pts = series(p);
    var chart = pts.length >= 2 ? VB.lineChart(pts, function (c) { return money(c); }, "Market price over time", { h: 150, axis: false }) + historyLine(pts) : "";
    return '<section class="panel pricebox"><div class="pb-k">Market price · ' + esc(cond) + (pr.printing ? " · " + esc(pr.printing) : "") + "</div>" +
      '<div class="pb-v">' + money(p.unitCents) + "</div>" + change + chart +
      '<div class="pb-src">' + VB.priceChips(p.rows) + '<span class="muted">' + (pr.state === "priced" ? esc(pr.src) + (pr.asOf ? " · as of " + esc(pr.asOf) : "") : pr.state === "kept" ? "Last listed JustTCG / TCGplayer price" : pr.state === "none" ? "No price available" : "PriceCharting price from your export") +
      (p.qty > 1 ? " · ×" + p.qty + " = " + money(p.valueCents) : "") + "</span></div>" +
      '<div class="muted pb-match">Matched to ' + esc(p.match.source) + " " + esc(p.match.id) + " · " + Math.round(p.match.confidence * 100) + "% · " + esc(p.match.method) + "</div></section>";
  }
  function copyRow(e, up) {
    var cond = (e.price || {}).cond;
    return '<div class="copy" data-key="' + esc(e.key) + '"><div class="cp-f"><span class="cp-k">Added</span><span>' + (e.dateEntered ? esc(VB.fmtDate(e.dateEntered) + ", " + e.dateEntered.slice(0, 4)) : "—") + "</span></div>" +
      '<label class="cp-f"><span class="cp-k">Condition</span>' + (e.graded ? "<span>" + esc(e.grade) + " (graded)</span>" :
        "<select" + (up ? "" : " disabled") + ">" + CONDS.map(function (c) { return '<option value="' + c[0] + '"' + (c[0] === (cond || "NM") ? " selected" : "") + ">" + c[1] + "</option>"; }).join("") + "</select>") + "</label>" +
      '<label class="cp-f"><span class="cp-k">Quantity</span><input type="number" min="1" max="999" value="' + e.qty + '"' + (up ? "" : " disabled") + "></label>" +
      (e.folder || e.notes ? '<div class="cp-f"><span class="cp-k">Notes</span><span>' + esc([e.folder, e.notes].filter(Boolean).join(" · ")) + "</span></div>" : "") +
      '<div class="cp-act"><button type="button" class="blackbtn" data-save' + (up ? "" : " disabled") + '>Save</button><button type="button" class="redlink" data-remove' + (up ? "" : " disabled") + ">Remove</button></div></div>";
  }
  function copyBox(p) {
    var up = VB.manage && VB.manage.up();
    return '<section class="panel copybox"><h3>Your cop' + (p.rows.length > 1 ? "ies" : "y") + "</h3>" + p.rows.map(function (e) { return copyRow(e, up); }).join("") +
      (up ? "" : '<p class="muted">Editing needs ' + (window.VB_HOSTED ? "the site's card service, which isn't answering right now." : "the local server: run <code>python3 scripts/serve.py</code> and open http://127.0.0.1:8123.") + "</p>") +
      (msg ? '<p class="cp-msg" role="status">' + msg + "</p>" : "") + "</section>";
  }
  function alsoIn(p) {
    var e = p.rows[0], chips = [];
    (e.species || []).forEach(function (d) {
      var face = VB.dexFace(d), mine = p.rows.some(function (r) { return VB.byEntryKey[r.key] === face; });
      chips.push('<button type="button" class="slotchip" data-dex="' + d + '"><span class="dot" style="background:' + VB.REGION_COLORS[regionOf(d)] + '"></span>Pokédex ' + VB.pad3(d) + " " + esc(DEX[d - 1].name) + (mine ? " · shown in slot" : "") + "</button>");
    });
    var mineB = VB.binders ? VB.binders.containing(e.key) : [];
    mineB.forEach(function (b) { chips.push('<a class="slotchip" href="#' + esc(b.go) + '" data-go="' + esc(b.go) + '"><span class="dot" style="background:' + b.color + '"></span>' + esc(b.name) + "</a>"); });
    var list = VB.binders ? VB.binders.list() : [];
    return '<section class="also"><h3>Also in</h3><div class="also-row">' + chips.join("") +
      (list.length ? '<span class="addto"><select id="addToSel" aria-label="Binder">' + list.map(function (b) { return '<option value="' + esc(b.bid) + '">' + esc(b.name) + "</option>"; }).join("") + '</select><button type="button" class="ghostbtn" data-addto>+ Add to a binder</button></span>'
        : '<button type="button" class="ghostbtn" data-newbinder>+ Add to a binder</button>') + "</div></section>";
  }
  function regionOf(d) { var r = VB.REG.filter(function (x) { return d >= x.start && d <= x.end; })[0]; return r ? r.key : ""; }
  function others(p) {
    var sp = (p.rows[0].species || [])[0];
    var list = VB.pockets.filter(function (x) { return x !== p && (sp ? (x.rows[0].species || []).indexOf(sp) >= 0 : x.name === p.name); }).sort(function (a, b) { return b.unitCents - a.unitCents; });
    if (!list.length) return "";
    return '<section class="others2"><div class="sec-h"><h2>Other ' + esc(sp ? DEX[sp - 1].name : p.name) + " you own</h2>" + (sp ? '<button type="button" class="ghostbtn" data-dex="' + sp + '">Show in Pokédex</button>' : "") + "</div>" +
      '<div class="ja">' + list.slice(0, 12).map(function (x) {
        var s = VB.setsByKey[x.set];
        return '<a class="ja-card" href="#card/' + encodeURIComponent(x.key) + '" data-go="card/' + esc(x.key) + '"><span class="ja-img' + VB.pcCls(x.images) + '">' + VB.imgTag(x.images, { lazy: true, alt: x.name, fbHtml: VB.placeholder(x.name, s ? s.name : x.set, x.number) }) + "</span>" +
          '<span class="ja-n">' + esc(x.name) + (x.variant ? " · " + esc(x.variant) : "") + '</span><span class="ja-s">' + esc(s ? s.name : x.set) + '</span><span class="ja-v">' + money(x.unitCents) + "</span></a>";
      }).join("") + "</div></section>";
  }
  function render(key) {
    if (key) { if (key !== curKey) { msg = ""; last = null; } curKey = key; }
    H = D.history;   // a live update can bring history where the page had none
    var p = VB.pocketByKey[curKey], v = $("cardView");
    if (!p) {
      var back = last && VB.setsByKey[last.set] ? '<a href="#binder/' + encodeURIComponent(last.set) + '" data-go="binder/' + esc(last.set) + '">Back to ' + esc(last.sname) + "</a>"
        : last ? '<a href="#binders" data-go="binders">Back to your binders</a>' : "";   // its set binder went with the last card
      v.innerHTML = '<nav class="crumb"><a href="#binders" data-go="binders">Binders</a></nav><p class="empty-msg">' +
        (last ? esc(last.name) + " isn't in your collection any more. " : "That card isn't in your collection any more. ") + back + "</p>";
      return;
    }
    var s = VB.setsByKey[p.set], sname = s ? s.name : p.set.replace(/^Pokemon /, ""), color = VB.colorFor(p.set), nb = neighbors(p), m = p.match;
    last = { set: p.set, sname: sname, name: p.name };
    v.innerHTML = '<nav class="crumb"><a href="#binders" data-go="binders">Binders</a><span>/</span><a href="#binder/' + encodeURIComponent(p.set) + '" data-open-set>' + esc(sname) + "</a><span>/</span><b>" + esc(p.name) + "</b></nav>" +
      '<div class="cardpage"><div class="cp-left"><div class="cp-page" style="--bc:' + color + '"><div class="cp-sheet' + VB.pcCls(p.images) + '">' +
      VB.imgTag(p.images, { large: true, alt: p.name, fbHtml: VB.placeholder(p.name, sname, p.number) }) + "</div></div>" +
      '<div class="cp-nav">' + (nb.prev ? '<a class="navpill" href="#card/' + encodeURIComponent(nb.prev.key) + '" data-go="card/' + esc(nb.prev.key) + '">‹ #' + esc(nb.prev.number) + "</a>" : "<span></span>") +
      (nb.next ? '<a class="navpill" href="#card/' + encodeURIComponent(nb.next.key) + '" data-go="card/' + esc(nb.next.key) + '">#' + esc(nb.next.number) + " ›</a>" : "<span></span>") + "</div></div>" +
      '<div class="cp-right"><div class="cp-set"><span class="tick" style="background:' + color + '"></span>' + esc(sname) + " · #" + esc(p.number) + (m.rarity ? '<span class="rarity">' + esc(m.rarity) + "</span>" : "") + "</div>" +
      '<h1 class="mega name">' + esc(p.name) + "</h1>" + (p.variant || p.graded ? '<p class="subl">' + esc([p.variant, p.graded ? p.grade : ""].filter(Boolean).join(" · ")) + "</p>" : "") +
      priceBox(p) + copyBox(p) + alsoIn(p) + "</div></div>" + others(p);
  }
  var v = $("cardView");
  v.addEventListener("click", function (ev) {
    var a = ev.target, p = VB.pocketByKey[curKey]; if (!p) return;
    var t;
    if ((t = a.closest("[data-open-set]"))) { ev.preventDefault(); VB.openBinder(p.set, { sel: p.key }); return; }
    if ((t = a.closest("[data-dex]"))) { VB.dexJump(+t.getAttribute("data-dex")); return; }
    if (a.closest("[data-newbinder]")) { VB.binders.create(); return; }
    if (a.closest("[data-addto]")) {
      var id = $("addToSel").value;
      if (VB.binders.addCard(id, p.rows[0].key)) { msg = "Added to " + esc(VB.binders.list().filter(function (b) { return b.bid === id; })[0].name) + "."; render(); }
      return;
    }
    var row = a.closest(".copy"), save = a.closest("[data-save]"), rm = a.closest("[data-remove]");
    if (!row || !(save || rm) || !VB.manage) return;
    var key = row.getAttribute("data-key"), sel = row.querySelector("select"), qty = row.querySelector("input");
    if (rm && !confirm("Remove this card from your collection?")) return;
    var req = rm ? VB.manage.remove(key) : VB.manage.save(key, { qty: parseInt(qty.value, 10), condition: sel && sel.value ? sel.value : undefined });
    var done = rm ? "Removed." : "Saved.", on = curKey;
    req.then(function () {
      msg = done + " Updating your pages…"; render();
      // The page data comes back with the change in it (VB.refreshData redraws this page); then just say it's done.
      return VB.manage.updated().then(function () { if (curKey === on) { msg = done; render(); } }, function (e) {
        if (curKey === on) { msg = done + " Your pages didn't update (" + esc(e.message) + '). <button type="button" class="link" data-reload>Reload</button>'; render(); }
      });
    }, function (e) { msg = esc(e.message); render(); });
  });
  v.addEventListener("click", function (ev) { if (ev.target.closest("[data-reload]")) location.reload(); });
  VB.cardRender = function () { render(); };
  VB.registerTab("card", "cardView", render, "card");
})();
