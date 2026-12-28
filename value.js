// Value tab: collection value over time from the snapshots build.py saves in data/history/.
// Each snapshot holds the prices from that build (TCGplayer per condition, or PriceCharting where noted); nothing is estimated.
(function () {
  "use strict";
  var VB = window.VB; if (!VB) return;
  var D = VB.D, $ = VB.$, esc = VB.esc, money = VB.money, H = D.history;
  var signed = function (c) { return (c > 0 ? "+" : c < 0 ? "−" : "±") + money(Math.abs(c)); };
  var pct = function (now, was) { if (!was) return now ? "new" : "0%"; var p = 100 * (now - was) / was; return (p > 0 ? "+" : p < 0 ? "−" : "") + Math.abs(p).toFixed(Math.abs(p) < 10 ? 1 : 0) + "%"; };
  var cls = function (c) { return c > 0 ? "up" : c < 0 ? "down" : ""; };
  var fmtDate = function (d) { var t = new Date(d + "T12:00:00"); return isNaN(t) ? d : t.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }); };
  var BASIS = function (b) { return b === "pricecharting" ? "PriceCharting" : "TCGplayer per condition"; };
  var RANGES = [["1w", "1W", 7], ["1m", "1M", 30], ["all", "All", 0]];
  var range = "all";

  // Pair this build's rows with the previous snapshot's by stable row key; rows whose details changed
  // between exports are paired by PriceCharting id + grade so they don't show up as removed + new.
  function diff() {
    var prev = H.prev.items, now = {}, out = { changed: [], added: [], removed: [] };
    D.entries.forEach(function (e) { now[e.key] = { u: e.unitCents, v: e.valueCents, q: e.qty, pc: e.pcId, g: e.grade, n: e.product, s: e.console, e: e }; });
    var lp = Object.keys(prev).filter(function (k) { return !now[k]; }), ln = Object.keys(now).filter(function (k) { return !prev[k]; });
    var pairs = Object.keys(now).filter(function (k) { return prev[k]; }).map(function (k) { return [prev[k], now[k]]; });
    var pool = {};
    lp.forEach(function (k) { var id = prev[k].pc + "|" + prev[k].g; (pool[id] = pool[id] || []).push(prev[k]); });
    ln.forEach(function (k) {
      var x = now[k], id = x.pc + "|" + x.g;
      if (pool[id] && pool[id].length) pairs.push([pool[id].shift(), x]); else out.added.push(x);
    });
    Object.keys(pool).forEach(function (id) { out.removed = out.removed.concat(pool[id]); });
    out.changed = pairs.map(function (p) { return { was: p[0], now: p[1], d: p[1].u - p[0].u }; }).filter(function (c) { return c.d !== 0; });
    return out;
  }
  function thumb(e) {
    return e && e.images && e.images[0] ? '<img src="' + esc(e.images[0].thumb) + '" alt="" loading="lazy">' : '<span class="vph" title="No image yet"></span>';
  }
  function pocketOf(e) { return e && e.match ? VB.pocketByKey[e.console + "|" + e.match.id + "|" + (e.variant || "") + "|" + e.grade] : null; }
  function rangePoints(S, curIdx) {
    var cur = S[curIdx], days = RANGES.filter(function (r) { return r[0] === range; })[0][2];
    if (!days) return S.slice(0, curIdx + 1);
    var cut = Date.parse(cur.date + "T12:00:00") - days * 86400e3, start = 0;
    S.forEach(function (x, i) { if (i <= curIdx && Date.parse(x.date + "T12:00:00") <= cut) start = i; });  // the last snapshot on or before the cutoff is the baseline
    return S.slice(start, curIdx + 1);
  }
  function binderBars() {
    var sets = D.sets.map(VB.setSummary).filter(function (b) { return b.valueCents > 0; }).sort(function (a, b) { return b.valueCents - a.valueCents; });
    var top = sets.slice(0, 6), rest = sets.slice(6), max = top.length ? top[0].valueCents : 1;
    if (!top.length) return "";
    return '<div class="mvb"><h3>Most valuable binders</h3><div class="bars">' + top.map(function (b) {
      return '<a class="bar" href="#' + esc(b.go) + '" data-go="' + esc(b.go) + '" title="' + esc(b.name + " · " + money(b.valueCents)) + '"><i style="height:' + Math.max(4, Math.round(100 * b.valueCents / max)) + "%;background:" + b.color + '"></i></a>';
    }).join("") + '</div><ul class="legend">' + top.map(function (b) {
      return '<li><span class="tick" style="background:' + b.color + '"></span><span class="ln">' + esc(b.name) + "</span><b>" + money(b.valueCents) + "</b></li>";
    }).join("") + "</ul>" + (rest.length ? '<p class="muted">' + rest.length + " other binder" + (rest.length === 1 ? "" : "s") + " · " + money(rest.reduce(function (a, b) { return a + b.valueCents; }, 0)) + "</p>" : "") + "</div>";
  }
  function moves() {
    if (!H.prev) return "";
    var d = diff(), list = d.changed.slice().sort(function (a, b) { return Math.abs(b.d) - Math.abs(a.d); }).slice(0, 6);
    if (!list.length) return "";
    return '<section class="panel"><div class="sec-h"><h2>Biggest moves</h2><span class="muted">per card, since ' + esc(fmtDate(H.prev.date)) + " · " + d.changed.length + " price changes</span></div>" +
      '<table class="vt"><tbody>' + list.map(function (c) {
        var p = pocketOf(c.now.e), go = p ? ' data-go="card/' + esc(p.key) + '"' : "";
        return "<tr" + go + '><td class="th">' + thumb(c.now.e) + "</td><td>" + esc(c.now.n) + '<div class="sub">' + esc(c.now.s.replace(/^Pokemon /, "")) + (c.now.g !== "Raw" ? " · " + esc(c.now.g) : "") + "</div></td>" +
          '<td class="r muted">' + money(c.was.u) + " → " + money(c.now.u) + '</td><td class="r ' + cls(c.d) + '">' + (c.d > 0 ? "▲ " : "▼ ") + money(Math.abs(c.d)) + '</td><td class="r ' + cls(c.d) + '">' + pct(c.now.u, c.was.u) + "</td></tr>";
      }).join("") + "</tbody></table></section>";
  }
  function topCards() {
    var list = VB.pockets.slice().sort(function (a, b) { return b.unitCents - a.unitCents; });
    return '<section class="panel"><div class="sec-h"><h2>Top cards</h2><a href="#binder/all" data-act="allvalue">All ' + list.length + " by value</a></div>" +
      '<table class="vt top"><tbody>' + list.slice(0, 10).map(function (p, i) {
        var s = VB.setsByKey[p.set], sn = s ? s.name : p.set.replace(/^Pokemon /, "");
        return '<tr data-go="card/' + esc(p.key) + '"><td class="rk">' + (i + 1) + '</td><td class="th">' + thumb(p) + "</td><td><b>" + esc(p.name) + "</b>" + (p.variant ? " · " + esc(p.variant) : "") +
          '<div class="sub">' + esc(sn) + (p.match.rarity ? " · " + esc(p.match.rarity) : "") + (p.graded ? " · " + esc(p.grade) : "") + "</div></td>" +
          '<td class="bn"><span class="tick" style="background:' + VB.colorFor(p.set) + '"></span>' + esc(sn) + '</td><td class="r"><b>' + money(p.unitCents) + "</b>" + (p.qty > 1 ? '<div class="sub">×' + p.qty + "</div>" : "") + "</td></tr>";
      }).join("") + "</tbody></table></section>";
  }
  function render() {
    H = D.history;   // VB.setData can swap in new history
    var v = $("valueView");
    var head = '<div class="phead"><div><h1 class="title">Value</h1><p class="subl">TCGplayer market price at each card\'s condition</p></div>' +
      '<div class="seg range" role="group" aria-label="Range">' + RANGES.map(function (r) { return '<button type="button" data-range="' + r[0] + '" class="' + (range === r[0] ? "on" : "") + '" aria-pressed="' + (range === r[0]) + '">' + r[1] + "</button>"; }).join("") + "</div></div>";
    if (!H || !H.series || !H.series.length) {
      v.innerHTML = head + '<section class="panel"><p>This build didn\'t save a value snapshot (it was run with <code>--no-history</code>). Run <code>python3 scripts/build.py</code> to start tracking.</p></section>' + topCards();
      return;
    }
    var S = H.series, curIdx = S.map(function (x) { return x.date; }).indexOf(H.current); if (curIdx < 0) curIdx = S.length - 1;
    var cur = S[curIdx], pts = rangePoints(S, curIdx), base = pts[0];
    var dv = cur.totalCents - base.totalCents, dc = cur.cards - base.cards;
    var switched = pts.filter(function (x, i) { return i && x.basis !== pts[i - 1].basis; })[0];
    var prevOf = switched ? pts[pts.indexOf(switched) - 1] : null;
    var html = head + '<section class="panel vbig"><div class="vb-l"><div class="pb-k">Collection value · ' + esc(fmtDate(cur.date)) + "</div>" +
      '<div class="pb-v">' + money(cur.totalCents) + "</div>" +
      (base !== cur ? '<div class="chg ' + cls(dv) + '">' + (dv > 0 ? "▲ " : dv < 0 ? "▼ " : "") + money(Math.abs(dv)) + " (" + pct(cur.totalCents, base.totalCents) + ") since " + esc(fmtDate(base.date)) +
        '<span class="muted"> · ' + (dc >= 0 ? dc + " card" + (dc === 1 ? "" : "s") + " added" : -dc + " fewer card" + (dc === -1 ? "" : "s")) + "</span></div>" : '<div class="muted">No earlier snapshot in this range.</div>') +
      (switched ? '<div class="callout">Prices switched from ' + BASIS(prevOf.basis) + " to " + BASIS(switched.basis) + " on " + esc(fmtDate(switched.date)) + ", so part of this change is that switch, not the market.</div>" : "") +
      VB.lineChart(pts.map(function (x) { return { date: x.date, y: x.totalCents, note: x.cards + " card" + (x.cards === 1 ? "" : "s") }; }),
        function (c) { return "$" + Math.round(c / 100).toLocaleString("en-US"); }, "Collection value over time", { tip: money }) +   // axis in dollars, hover to the cent
      '<p class="muted">' + pts.length + " snapshot" + (pts.length === 1 ? "" : "s") + " · one per build day, saved in <code>data/history/" + esc(H.folder) + "/</code></p></div>" +
      '<div class="vb-r">' + binderBars() + "</div></section>" +
      (curIdx !== S.length - 1 ? '<div class="warn">This build was filed under ' + esc(cur.date) + ", but newer snapshots exist.</div>" : "") +
      moves() + topCards() +
      '<details class="panel snaps"><summary>All snapshots (' + S.length + ")</summary>" +
      '<table class="vt"><thead><tr><th>Date</th><th class="r">Value</th><th class="r">Change</th><th class="r">Cards</th><th class="r">Prices</th></tr></thead><tbody>' +
      S.slice().reverse().map(function (x, j, arr) {
        var p = arr[j + 1];
        return "<tr" + (x.date === H.current ? ' class="cur"' : "") + "><td>" + esc(fmtDate(x.date)) + (x.date === H.current ? " (this build)" : "") + '</td><td class="r">' + money(x.totalCents) + '</td><td class="r ' + (p ? cls(x.totalCents - p.totalCents) : "") + '">' +
          (p ? signed(x.totalCents - p.totalCents) + " (" + pct(x.totalCents, p.totalCents) + ")" : "—") + '</td><td class="r">' + x.cards + '</td><td class="r">' + BASIS(x.basis) + "</td></tr>";
      }).join("") + "</tbody></table></details>";
    v.innerHTML = html;
  }
  $("valueView").addEventListener("click", function (ev) {
    var r = ev.target.closest("[data-range]"); if (r) { range = r.getAttribute("data-range"); render(); return; }
    if (ev.target.closest('[data-act="allvalue"]')) { ev.preventDefault(); VB.openBinder("all", { sort: "value", q: "" }); }
  });
  VB.registerTab("value", "valueView", render, "value");
})();
