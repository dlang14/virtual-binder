// Home and the Binders list: every binder as a colored cover (sets, the Pokédex by region, your own binders,
// and All cards for the whole collection). Everything shown comes from the page data; nothing is estimated.
(function () {
  "use strict";
  var VB = window.VB; if (!VB) return;
  var D = VB.D, $ = VB.$, esc = VB.esc, money = VB.money, T = D.totals;

  function custom() { return VB.binders ? VB.binders.list() : []; }
  function thumbOf(srcs) { return srcs && srcs[0] ? srcs[0].thumb || srcs[0].img : ""; }
  function coverHTML(b, tag) {
    return '<a class="bcover" href="#' + esc(b.go) + '" data-go="' + esc(b.go) + '" style="--bc:' + b.color + '">' +
      '<span class="cv3d"><span class="cv-spine"></span>' + (b.cover ? '<span class="cv-card"><img loading="lazy" src="' + esc(thumbOf(b.cover)) + '" alt=""></span>' : '<span class="cv-blank">' + esc(b.name) + "</span>") +
      (tag ? '<span class="cv-tag" title="' + esc(tag.title) + '">' + esc(tag.text) + "</span>" : "") + "</span>" +
      '<span class="cv-name">' + esc(b.name) + '</span><span class="cv-line">' + esc(b.line) + '</span><span class="cv-bar"><i style="width:' + Math.round(100 * Math.min(1, b.pct || 0)) + '%"></i></span></a>';
  }
  var NEW = '<button type="button" class="bcover new" data-act="newbinder"><span class="cv3d"><span class="cv-plus">+</span><span>New binder</span></span></button>';

  // ---- Home ----
  function suggested(sets) {
    // the set binder holding your most recently added card
    var best = null; sets.forEach(function (b) { if (b.added && (!best || b.added > best.added)) best = b; });
    return best;
  }
  function homeCovers() {
    var sets = D.sets.map(VB.setSummary), sug = suggested(sets), out = [], seen = {};
    var add = function (b, tag) { if (b && !seen[b.id] && out.length < 4) { seen[b.id] = 1; out.push({ b: b, tag: tag }); } };
    if (sug) add(sug, { text: "Suggested", title: "Your most recently added card is in this binder" });
    var dex = VB.dexSummaries().filter(function (r) { return r.have; }).sort(function (a, b) { return b.have - a.have; })[0];
    add(dex);
    custom().forEach(function (b) { add(b, b.shared && window.VB_HOSTED ? { text: "Shared", title: "Visible read-only in Friends\u2019 Binders" } : null); });
    sets.slice().sort(function (a, b) { return b.valueCents - a.valueCents; }).forEach(function (b) { add(b); });
    return out.map(function (x) { return coverHTML(x.b, x.tag); }).join("") + NEW;
  }
  function justAdded() {
    var list = VB.pockets.filter(function (p) { return p.added; }).sort(function (a, b) { return (a.added < b.added ? 1 : a.added > b.added ? -1 : 0) || b.unitCents - a.unitCents; });
    var show = list.slice(0, 5), more = list.length - show.length;
    if (!show.length) return '<p class="muted">Cards you add show up here.</p>';
    return '<div class="ja">' + show.map(function (p) {
      var s = VB.setsByKey[p.set];
      return '<a class="ja-card" href="#card/' + encodeURIComponent(p.key) + '" data-go="card/' + esc(p.key) + '"><span class="ja-img' + VB.pcCls(p.images) + '">' +
        VB.imgTag(p.images, { lazy: true, alt: p.name, fbHtml: VB.placeholder(p.name, s ? s.name : p.set, p.number) }) + "</span>" +
        '<span class="ja-n">' + esc(p.name) + '</span><span class="ja-s">' + esc(s ? s.name : p.set.replace(/^Pokemon /, "")) + '</span><span class="ja-v">' + money(p.unitCents) + "</span></a>";
    }).join("") + (more > 0 ? '<button type="button" class="ja-more" data-act="seeall"><b>+' + more + "</b><span>See all</span></button>" : "") + "</div>";
  }
  function dexWidget() {
    var regs = VB.dexSummaries(), got = VB.totalGot();
    return '<section class="dexw"><div class="dw-h"><span>Pokédex</span><a href="#pokedex" data-go="dex">All ' + regs.length + " regions</a></div>" +
      '<div class="dw-big"><b>' + got.toLocaleString("en-US") + "</b> of " + VB.DEX.length.toLocaleString("en-US") + "</div>" +
      '<div class="dw-rows">' + regs.map(function (r) {
        return '<a class="dw-row" href="#pokedex-' + r.key + '" data-go="dex/' + r.key + '"><span>' + esc(r.region) + '</span><span class="dw-bar"><i style="width:' + Math.round(100 * r.pct) + "%;background:" + r.color + '"></i></span><span class="dw-c">' + r.have + "/" + r.total + "</span></a>";
      }).join("") + "</div></section>";
  }
  function renderHome() {
    T = D.totals;   // VB.setData can swap in new totals
    $("homeView").innerHTML = '<p class="hello">Welcome back</p>' +
      '<div class="hero"><h1 class="mega">' + T.cards.toLocaleString("en-US") + " cards, " + D.sets.length + " sets,<br><span>" + money(T.valueCents) + "</span> on the shelf.</h1>" +
      VB.searchPill("homeFind", "Search " + T.cards.toLocaleString("en-US") + " cards…") + "</div>" +
      '<div class="sec-h"><h2>Pick up a binder</h2><a href="#binders" data-go="binders">All binders</a></div><div class="covers">' + homeCovers() + "</div>" +
      '<div class="home-cols"><section class="panel"><div class="sec-h"><h2>Just added</h2></div>' + justAdded() + "</section>" + dexWidget() + "</div>";
  }
  var hv = $("homeView");
  hv.addEventListener("keydown", function (ev) { if (ev.target.id === "homeFind" && ev.key === "Enter") VB.openBinder("all", { q: ev.target.value, sort: "value" }); });
  hv.addEventListener("search", function (ev) { if (ev.target.id === "homeFind" && ev.target.value) VB.openBinder("all", { q: ev.target.value, sort: "value" }); });

  // ---- Binders list ----
  function renderList() {
    var sets = D.sets.map(VB.setSummary), mine = custom(), n = sets.length + VB.REG.length + mine.length + 1;
    var presets = VB.binders ? VB.binders.presets : [];
    var wishCover = VB.wishlist ? coverHTML(VB.wishlist.summary(), window.VB_HOSTED && VB.wishlist.settings().shared ? { text: "Shared", title: "Visible read-only in Friends\u2019 Binders" } : { text: "Wishlist", title: "Built-in wishlist (separate from your collection)" }) : "";
    $("listView").innerHTML = '<div class="phead"><div><h1 class="title">Binders</h1><p class="subl">' + (n + (wishCover ? 1 : 0)) + " binders: your wishlist, your own, one per set, and the Pokédex by region.</p></div></div>" +
      '<div class="sec-h"><h2>Your binders</h2></div><div class="covers">' + wishCover + mine.map(function (b) { return coverHTML(b, b.shared && window.VB_HOSTED ? { text: "Shared", title: "Visible read-only in Friends\u2019 Binders" } : null); }).join("") + NEW + "</div>" +
      (presets.length ? '<p class="presets">Start from a preset: ' + presets.map(function (p) { return '<button type="button" class="chipbtn" data-preset="' + esc(p.id) + '">' + esc(p.name) + "</button>"; }).join("") + "</p>" : "") +
      '<div class="sec-h"><h2>Sets</h2><span class="muted">' + sets.length + " sets you own cards from, plus all of them together</span></div>" +
      '<div class="covers">' + coverHTML(VB.allSummary(), window.VB_HOSTED && VB.binders && VB.binders.allCards().shared ? { text: "Shared", title: "Visible read-only in Friends\u2019 Binders" } : null) + sets.map(function (b) { return coverHTML(b); }).join("") + "</div>" +
      '<div class="sec-h"><h2>Pokédex</h2><span class="muted">' + VB.totalGot() + " of " + VB.DEX.length.toLocaleString("en-US") + " species</span></div>" +
      VB.regionTiles(true);
  }

  function onClick(ev) {
    var a = ev.target.closest("[data-act],[data-preset]"); if (!a) return;
    if (a.hasAttribute("data-preset")) { VB.binders.fromPreset(a.getAttribute("data-preset")); return; }
    var act = a.getAttribute("data-act");
    if (act === "newbinder" && VB.binders) VB.binders.create();
    else if (act === "seeall") VB.openBinder("all", { sort: "added", q: "" });
  }
  hv.addEventListener("click", onClick);
  $("listView").addEventListener("click", onClick);
  VB.registerTab("home", "homeView", renderHome, "home");
  VB.registerTab("binders", "listView", renderList, "binders");
})();
