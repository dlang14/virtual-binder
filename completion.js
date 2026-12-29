// Set Completion: pick any TCGdex set and see every card in it, in set-number order, with the ones
// you own highlighted (and your value for them, as priced in the binder). A filter shows all cards, just what you
// own, or just what's missing. Prices on missing cards are TCGdex's market prices (TCGplayer, else
// Cardmarket); a card with no price shows "—". Sets precomputed with `build.py --sets` are embedded in
// binder-data.js; any other set is fetched from TCGdex on demand and cached in this browser.
(function () {
  "use strict";
  var VB = window.VB; if (!VB) return;
  var D = VB.D, $ = VB.$, esc = VB.esc, money = VB.money;
  var SETS = D.dexSets || [], OWNED = D.ownedDex || {}, PRE = D.completion || {};
  var SKEY = "virtualBinder.completionSet.v1", CKEY = "virtualBinder.setCache.v2.", OLDCKEY = "virtualBinder.setCache.v1.", TTL = 3 * 86400e3, API = "https://api.tcgdex.net/v2/en/";
  var VARIANTS = ["normal", "holofoil", "reverse-holofoil", "1st-edition-holofoil", "1st-edition-normal", "unlimited-holofoil", "unlimited"];
  var byId = {}; SETS.forEach(function (s) { byId[s.id] = s; });
  var FILTERS = [["all", "All"], ["owned", "Owned"], ["missing", "Missing"]];
  var added = {};  // card id -> copies added this visit, until the rebuilt page data arrives (VB.setData)
  VB.onData(function () {
    SETS = D.dexSets || []; OWNED = D.ownedDex || {}; PRE = D.completion || {};
    byId = {}; SETS.forEach(function (s) { byId[s.id] = s; });
    added = {};   // the new data counts them now
  });
  var PLUS = '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M8 2.5v11M2.5 8h11" stroke="currentColor" stroke-width="2" stroke-linecap="round" fill="none"/></svg>';
  var ui = { set: null, filter: "all", q: "", open: false, loading: null, err: null, data: {} };
  try { ui.set = localStorage.getItem(SKEY); ui.filter = localStorage.getItem(SKEY + ".filter") || "all"; } catch (err) {}
  if (!FILTERS.some(function (f) { return f[0] === ui.filter; })) ui.filter = "all";
  if (!ui.set || !byId[ui.set]) {
    // default: the set you own the most cards from
    var best = null; Object.keys(OWNED).forEach(function (s) { var n = Object.keys(OWNED[s]).length; if (byId[s] && (!best || n > best.n)) best = { s: s, n: n }; });
    ui.set = best ? best.s : (SETS[0] || {}).id;
  }

  // Same rule as pick_price() in build.py.
  function pickPrice(pr) {
    var tp = (pr && pr.tcgplayer) || {}, vs = VARIANTS.filter(function (v) { return tp[v]; }).concat(Object.keys(tp).filter(function (v) { return VARIANTS.indexOf(v) < 0 && tp[v] && typeof tp[v] === "object"; }));
    for (var i = 0; i < vs.length; i++) { var mp = tp[vs[i]].marketPrice; if (typeof mp === "number" && mp > 0) return { c: Math.round(mp * 100), cur: "USD", src: "TCGplayer market", var: vs[i], pid: tp[vs[i]].productId, upd: String(tp.updated || "").slice(0, 10) }; }
    var cm = (pr && pr.cardmarket) || {};
    var ks = ["trend", "avg"];
    for (var j = 0; j < ks.length; j++) if (typeof cm[ks[j]] === "number" && cm[ks[j]] > 0) return { c: Math.round(cm[ks[j]] * 100), cur: "EUR", src: "Cardmarket " + ks[j], upd: String(cm.updated || "").slice(0, 10) };
    return null;
  }
  // Old (v1) cache entries are dropped. A cached set is used only if it has the full shape a live fetch makes.
  try { Object.keys(localStorage).forEach(function (k) { if (k.indexOf(OLDCKEY) === 0) localStorage.removeItem(k); }); } catch (err) {}
  function goodShape(d) { return d && d.complete && Array.isArray(d.cards) && d.cards.length && d.cards.every(function (c) { return c && c.id && "img" in c && "price" in c; }); }
  function cached(id) {
    try { var j = JSON.parse(localStorage.getItem(CKEY + id) || "null"); if (j && Date.now() - j.t < TTL && goodShape(j.d)) return j.d; localStorage.removeItem(CKEY + id); } catch (err) {}
    return null;
  }
  function store(id, d) {
    try { localStorage.setItem(CKEY + id, JSON.stringify({ t: Date.now(), d: d })); }
    catch (err) { // full: drop other cached sets and try once more
      try { Object.keys(localStorage).forEach(function (k) { if (k.indexOf(CKEY) === 0 && k !== CKEY + id) localStorage.removeItem(k); }); localStorage.setItem(CKEY + id, JSON.stringify({ t: Date.now(), d: d })); } catch (err2) {}
    }
  }
  function getJSON(url) { return fetch(url).then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); }); }
  // Fetch a set and each card's price from TCGdex (CORS-enabled, so this also works from file://).
  function fetchSet(id, force) {
    if (!force && PRE[id]) return Promise.resolve(PRE[id]);
    if (!force) { var c = cached(id); if (c) return Promise.resolve(c); }
    var tok = {}; ui.loading = { id: id, done: 0, total: 0, tok: tok }; render();
    return getJSON(API + "sets/" + encodeURIComponent(id)).then(function (s) {
      var cards = (s.cards || []).map(function (c) { return { id: c.id, n: c.localId, name: c.name, img: c.image || null, rarity: null, price: null }; });
      var d = { id: id, name: s.name, release: s.releaseDate, official: (s.cardCount || {}).official, fetched: new Date().toLocaleDateString("en-CA"), cards: cards, live: true };
      ui.data[id] = d; ui.loading.total = cards.length; render(); fillImages(d);
      var next = 0, failed = 0;
      function worker() {
        if (next >= cards.length) return Promise.resolve();
        var c = cards[next++];
        return getJSON(API + "cards/" + encodeURIComponent(c.id)).then(function (f) { c.rarity = f.rarity || null; c.price = pickPrice(f.pricing); }, function () { failed++; })
          .then(function () { ui.loading.done++; if (ui.loading.tok === tok && ui.set === id) progress(); return worker(); });
      }
      var ws = []; for (var i = 0; i < 6; i++) ws.push(worker());
      return Promise.all(ws).then(function () { d.complete = failed === 0; d.failed = failed; if (d.complete) store(id, d); return d; });
    });
  }
  // TCGdex has no picture for some cards (Classic Collection reprints, Galleries, promos); the server finds one elsewhere. Its
  // sources fail now and then, so a set that comes back incomplete is asked for again (answers are cached server-side).
  var fillTries = {};
  function fillImages(d) {
    var left = function () { return d.cards.filter(function (c) { return !c.img && !c.alt; }).length; };
    if (!left() || (fillTries[d.id] || 0) >= 3 || fillTries[d.id + ".busy"]) return;
    fillTries[d.id] = (fillTries[d.id] || 0) + 1; fillTries[d.id + ".busy"] = true;
    fetch("/api/catalog/set-images?set=" + encodeURIComponent(d.id)).then(function (r) { return r.ok ? r.json() : null; }).then(function (j) {
      var im = j && j.images; if (!im) return;
      d.cards.forEach(function (c) { if (!c.img && im[c.id] && im[c.id].thumb) c.alt = im[c.id].thumb; });
      if (ui.set === d.id) render();
    }).catch(function () {}).then(function () { fillTries[d.id + ".busy"] = false; if (left()) setTimeout(function () { fillImages(d); }, 2000); });
  }
  function select(id, force) {
    ui.set = id; ui.err = null; ui.open = false; ui.q = "";
    var inp = $("setSearch"); if (inp) { inp.value = ""; inp.blur(); }
    try { localStorage.setItem(SKEY, id); } catch (err) {}
    render();
    fetchSet(id, force).then(function (d) { ui.data[id] = d; if (ui.loading && ui.loading.id === id) ui.loading = null; if (ui.set === id) render(); fillImages(d); },
      function (err) { if (ui.loading && ui.loading.id === id) ui.loading = null; if (ui.set === id) { ui.err = err.message || String(err); render(); } });
  }

  var priceTxt = function (p) { return p ? (p.cur === "USD" ? money(p.c) : "€" + (p.c / 100).toFixed(2)) : "—"; };
  var priceTitle = function (p) { return p ? p.src + (p.var ? " (" + p.var + ")" : "") + " price" + (p.upd ? ", updated " + p.upd : "") + ", via TCGdex" : "TCGdex has no market price for this card"; };
  function links(c, setName) {
    var q = encodeURIComponent(c.name + " " + setName);
    var tcg = c.price && c.price.pid ? "https://www.tcgplayer.com/product/" + encodeURIComponent(c.price.pid) : "https://www.tcgplayer.com/search/pokemon/product?productLineName=pokemon&q=" + q;
    var pc = "https://www.pricecharting.com/search-products?type=prices&q=" + encodeURIComponent(c.name + " " + c.n + " " + setName);
    return '<a href="' + esc(tcg) + '" target="_blank" rel="noopener">TCGplayer</a><a href="' + esc(pc) + '" target="_blank" rel="noopener">PriceCharting</a>';
  }
  // TCGdex "image" is a base URL; the file is <base>/low.webp (or /high.png, /low.png). If one fails,
  // try the next, then show a labeled sleeve. Nothing is remembered, so the next render tries again.
  var SUFFIX = ["/low.webp", "/high.png", "/low.png"];
  function sleeve(c, d) { return '<div class="noimg"><b>' + esc(c.name) + "</b>#" + esc(c.n) + ' · no image<a href="https://www.pricecharting.com/search-products?type=prices&q=' + esc(encodeURIComponent(c.name + " " + c.n + " " + d.name)) + '" target="_blank" rel="noopener">Find a photo</a></div>'; }
  function imgHTML(c, d) {
    if (c.alt && /^https:\/\//.test(c.alt)) return '<img src="' + esc(c.alt) + '" data-sleeve="' + esc(sleeve(c, d)) + '" alt="' + esc(c.name) + '" loading="lazy" decoding="async" referrerpolicy="no-referrer">';
    var base = typeof c.img === "string" ? c.img.replace(/\/(low|high)\.(webp|png|jpg)$/, "") : "";
    if (!/^https:\/\//.test(base)) return sleeve(c, d);
    return '<img src="' + esc(base + SUFFIX[0]) + '" data-base="' + esc(base) + '" data-k="0" data-sleeve="' + esc(sleeve(c, d)) + '" alt="' + esc(c.name) + '" loading="lazy" decoding="async" referrerpolicy="no-referrer">';
  }
  // Set-number order: plain numbers first, then prefixed ones (TG01, GG01, ...).
  function byNumber(a, b) {
    var x = VB.numKey(a.n), y = VB.numKey(b.n);
    return x[0] < y[0] ? -1 : x[0] > y[0] ? 1 : x[1] - y[1] || String(a.n).localeCompare(String(b.n), undefined, { numeric: true });
  }
  var canAdd = function () { return !!(VB.manage && VB.manage.up && VB.manage.up() && VB.manage.quickAdd); };
  var lastCards = {}, inspectInfo = {};   // by card id, for the hearts and the magnifiers
  function cardImgUrl(c) {
    if (c.alt && /^https:\/\//.test(c.alt)) return c.alt;
    var base = typeof c.img === "string" ? c.img.replace(/\/(low|high)\.(webp|png|jpg)$/, "") : "";
    return /^https:\/\//.test(base) ? base + "/low.webp" : "";
  }
  function cardHTML(c, d, ownedIdx) {
    var extra = added[c.id] || 0, own = ownedIdx && (ownedIdx.length || extra), add = canAdd();
    var img = imgHTML(c, d);
    lastCards[c.id] = { id: c.id, name: c.name, setId: d.id, setName: d.name, number: c.n, image: cardImgUrl(c), tcgplayerId: (c.price && c.price.pid) ? String(c.price.pid) : "" };
    var plus = add ? '<button type="button" class="cadd" data-quick="' + esc(c.id) + '" aria-label="' + (own ? "Add another copy of " : "Add ") + esc(c.name) + " #" + esc(c.n) + (own ? "" : " to your collection") + '" title="' + (own ? "Add another copy" : "Add to your collection") + '">' + PLUS + "</button>" : "";
    var wish = (!own && VB.wishlist) ? (function () {
      var on = VB.wishlist.has(c.id);
      return '<button type="button" class="cwish' + (on ? " on" : "") + (add ? "" : " solo") + '" data-wish="' + esc(c.id) + '" aria-pressed="' + on + '" aria-label="' + (on ? "Remove " + esc(c.name) + " from wishlist" : "Add " + esc(c.name) + " to wishlist") + '" title="' + (on ? "On wishlist — click to remove" : "Add to wishlist") + '">' + VB.wishlist.heartSvg(on) + "</button>";
    })() : "";
    var copies = own ? (ownedIdx || []).reduce(function (a, i) { return a + D.entries[i].qty; }, 0) + extra : 0;
    inspectInfo[c.id] = { name: c.name, set: d.name, number: c.n + (d.official ? "/" + d.official : ""), rarity: c.rarity || "", image: cardImgUrl(c),
      rows: [["Market price", c.price ? priceTxt(c.price) + " · " + (c.price.cur === "USD" ? "TCGplayer market" : c.price.src + ", EUR") : "No price on TCGdex yet"],
        ["You own", copies ? String(copies) : "None yet"]] };
    return '<div class="ccard' + (own ? " own" : add ? " addable" : "") + '"><div class="cimg"' + (add && !own ? ' data-quick="' + esc(c.id) + '"' : "") + ">" + img + "</div>" +
      VB.inspectBtn('data-insp="' + esc(c.id) + '"', c.name) + wish + plus +
      '<div class="cn" title="' + esc(c.name) + '">' + esc(c.name) + '</div><div class="cs">#' + esc(c.n) + (d.official ? "/" + d.official : "") + (c.rarity ? " · " + esc(c.rarity) : "") + "</div>" +
      (own ? '<div class="cp mine" title="Your value for all the copies you own, priced at each copy’s condition as in the binder">You own ' + (ownedIdx.reduce(function (a, i) { return a + D.entries[i].qty; }, 0) + extra) + " - " + (ownedIdx.length ? money(ownedIdx.reduce(function (a, i) { return a + D.entries[i].valueCents; }, 0)) + (extra ? " + " : "") : "") + (extra ? "new, price pending" : "") + "</div>"
        : '<div class="cp' + (c.price ? "" : " none") + '" title="' + esc(priceTitle(c.price)) + '">' + priceTxt(c.price) + (c.price ? ' <span class="src">' + (c.price.cur === "USD" ? "TCGplayer mkt" : esc(c.price.src) + ", EUR") + "</span>" : "") + "</div>") +
      '<div class="cl">' + links(c, d.name) + "</div></div>";
  }
  function pickerHTML() {
    var q = ui.q.toLowerCase(), list = SETS.filter(function (s) { return !q || (s.name + " " + s.id + " " + s.serie).toLowerCase().indexOf(q) >= 0; });
    var mine = list.filter(function (s) { return OWNED[s.id]; }), rest = list.filter(function (s) { return !OWNED[s.id]; });
    var opt = function (s) { var n = OWNED[s.id] ? Object.keys(OWNED[s.id]).length : 0; return '<button class="opt' + (s.id === ui.set ? " on" : "") + '" data-set="' + esc(s.id) + '"><span>' + esc(s.name) + '</span><small>' + esc(s.serie || "") + (s.total ? " · " + s.total + " cards" : "") + (n ? " · you own " + n : "") + (PRE[s.id] ? " · precomputed" : "") + "</small></button>"; };
    return ui.open ? '<div class="opts" role="listbox">' + (mine.length ? '<div class="og">Sets you own</div>' + mine.map(opt).join("") : "") +
      (rest.length ? '<div class="og">All sets, newest first</div>' + rest.slice(0, 400).map(opt).join("") : "") + (!list.length ? '<div class="og">No set matches.</div>' : "") + "</div>" : "";
  }
  function renderPicker() { var o = $("setOpts"); if (o) o.innerHTML = pickerHTML(); }
  var shell = false;
  function ensureShell() {
    if (shell) return;
    shell = true;
    $("completionView").innerHTML = '<section class="set"><div class="phead"><div><h1 class="title">Set completion</h1><p class="subl">Pick any set to see every card in it and which ones you own.</p></div></div>' +
      '<div class="spick"><input id="setSearch" type="search" placeholder="Search ' + SETS.length + ' sets: name, id or series…" autocomplete="off" aria-label="Find a set"><div id="setOpts"></div></div><div data-addbanner></div><div id="cbody"></div></section>';
  }
  function progress() {
    var m = document.querySelector("#cbody .cmeta"); if (m && ui.loading) m.textContent = "Loading prices from TCGdex: " + ui.loading.done + " / " + ui.loading.total + "…";
  }
  function render() {
    var s = byId[ui.set], d = ui.data[ui.set] || PRE[ui.set] || null;
    if (!SETS.length) { $("completionView").innerHTML = '<div class="bempty"><h2>Set Completion</h2><p>The set list from TCGdex wasn\'t available when this was built. Rebuild while online.</p></div>'; return; }
    ensureShell(); renderPicker();
    var html = "";
    if (!s) html += "";
    else if (ui.err && !d) html += '<div class="vnote"><b>Couldn\'t load ' + esc(s.name) + " from TCGdex</b> (" + esc(ui.err) + "). Check your connection and pick the set again, or precompute it with <code>python3 scripts/build.py --sets " + esc(s.id) + "</code> and reload.</div>";
    else if (!d) html += '<div class="vnote">Loading ' + esc(s.name) + " from TCGdex…</div>";
    else {
      var owned = {}, base = OWNED[d.id] || {};
      Object.keys(base).forEach(function (k) { owned[k] = base[k]; });
      d.cards.forEach(function (c) { if (added[c.id] && !owned[c.id]) owned[c.id] = []; });
      var have = d.cards.filter(function (c) { return owned[c.id]; }), miss = d.cards.filter(function (c) { return !owned[c.id]; });
      var all = d.cards.slice().sort(byNumber);
      var shown = ui.filter === "owned" ? all.filter(function (c) { return owned[c.id]; }) : ui.filter === "missing" ? all.filter(function (c) { return !owned[c.id]; }) : all;
      var pct = d.cards.length ? Math.round(1000 * have.length / d.cards.length) / 10 : 0;
      var usd = miss.filter(function (c) { return c.price && c.price.cur === "USD"; }), eur = miss.filter(function (c) { return c.price && c.price.cur === "EUR"; });
      var noP = miss.length - usd.length - eur.length;
      var cost = usd.reduce(function (a, c) { return a + c.price.c; }, 0), val = have.reduce(function (a, c) { return a + owned[c.id].reduce(function (x, i) { return x + D.entries[i].valueCents; }, 0); }, 0);
      var loading = ui.loading && ui.loading.id === d.id;
      html += '<div class="chead"><h3>' + esc(d.name) + ' <small>' + esc(s.serie || "") + (d.release ? " · released " + esc(d.release) : "") + " · " + esc(d.id) + "</small></h3>" +
        '<div class="vstats"><div class="stat"><div class="k">Owned</div><div class="v">' + have.length + " / " + d.cards.length + '</div><div class="s">' + pct + "% · " + money(val) + " your value</div></div>" +
        '<div class="stat"><div class="k">Missing</div><div class="v">' + miss.length + '</div><div class="s">' + usd.length + " with a TCGplayer price" + (eur.length ? ", " + eur.length + " Cardmarket only" : "") + (noP ? ", " + noP + " no price" : "") + "</div></div>" +
        '<div class="stat"><div class="k">Cost to complete</div><div class="v">' + (loading ? "…" : money(cost)) + '</div><div class="s">TCGplayer market, ' + usd.length + " card" + (usd.length === 1 ? "" : "s") + (miss.length - usd.length ? "; excludes " + (miss.length - usd.length) + " not priced in USD" : "") + "</div></div></div>" +
        '<div class="progress big"><i style="width:' + pct + '%"></i></div>' +
        '<div class="cbar"><span class="seg cfilter" role="group" aria-label="Show cards">' + FILTERS.map(function (f) {
          var n = f[0] === "owned" ? have.length : f[0] === "missing" ? miss.length : d.cards.length;
          return '<button data-filter="' + f[0] + '" class="' + (ui.filter === f[0] ? "on" : "") + '" aria-pressed="' + (ui.filter === f[0]) + '">' + f[1] + " (" + n + ")</button>";
        }).join("") + "</span>" +
        '<span class="cmeta">' + (loading ? "Loading prices from TCGdex: " + ui.loading.done + " / " + ui.loading.total + "…" : (PRE[d.id] && !d.live ? "Precomputed by build.py on " : "Fetched from TCGdex on ") + esc(d.fetched) + (d.failed ? " · " + d.failed + " card(s) failed to load, pick the set again to retry" : "")) + "</span>" +
        (loading ? "" : '<button class="btn sm" data-act="refresh" title="Fetch the card list and prices from TCGdex again">Refresh prices</button>') + "</div></div>" +
        '<h3 class="clh">' + (ui.filter === "owned" ? "Owned" : ui.filter === "missing" ? "Missing" : "All cards") + " (" + shown.length + ")</h3>" +
        (shown.length ? '<div class="cgrid">' + shown.map(function (c) { return cardHTML(c, d, owned[c.id]); }).join("") + "</div>"
          : ui.filter === "owned" ? '<p class="vsub">None yet.</p>' : '<div class="vnote"><b>Complete!</b> You own every card in this set.</div>') +
        '<p class="vsub">Cards are listed in set-number order. Missing-card prices are TCGdex\'s market prices: the TCGplayer market price in USD (normal print first, otherwise the first variant listed), or the Cardmarket trend in EUR when there\'s no TCGplayer price. Cards with no price show —. Owned cards show how many you own and your PriceCharting value for all those copies. Owned cards are matched by TCGdex card id, so rows only matched in the Pokémon TCG API, or Japanese prints, aren\'t counted here.</p>';
    }
    $("cbody").innerHTML = html;
    if (VB.manage && VB.manage.paint) VB.manage.paint();
  }
  function quick(id, opener) {
    VB.manage.quickAdd(id, function (cid, r) {
      var y = window.scrollY;
      added[cid] = (added[cid] || 0) + (r.qty || 1);
      render(); window.scrollTo(0, y);
      var b = v.querySelector('.cadd[data-quick="' + cid + '"]'); if (b) b.focus({ preventScroll: true });
    }, opener);
  }
  var v = $("completionView");
  v.addEventListener("error", function (ev) {
    var im = ev.target; if (!im || im.tagName !== "IMG" || !im.hasAttribute("data-sleeve")) return;
    if (!im.hasAttribute("data-base")) { var s0 = document.createElement("div"); s0.innerHTML = im.getAttribute("data-sleeve"); im.replaceWith(s0.firstChild); return; }
    var k = +im.getAttribute("data-k") + 1;
    if (k < SUFFIX.length) { im.setAttribute("data-k", k); im.src = im.getAttribute("data-base") + SUFFIX[k]; return; }
    var t = document.createElement("div"); t.innerHTML = im.getAttribute("data-sleeve"); im.replaceWith(t.firstChild);
  }, true);
  v.addEventListener("focusin", function (ev) { if (ev.target.id === "setSearch" && !ui.open) { ui.open = true; renderPicker(); } });
  v.addEventListener("input", function (ev) { if (ev.target.id === "setSearch") { ui.q = ev.target.value; ui.open = true; renderPicker(); } });
  v.addEventListener("keydown", function (ev) {
    if (ev.target.id !== "setSearch") return;
    if (ev.key === "Escape") { ui.open = false; ui.q = ""; ev.target.value = ""; renderPicker(); }
    if (ev.key === "Enter") { var first = v.querySelector(".opts .opt"); if (first) select(first.getAttribute("data-set")); }
  });
  v.addEventListener("click", function (ev) {
    var ib = ev.target.closest("[data-insp]");
    if (ib) { var info = inspectInfo[ib.getAttribute("data-insp")]; if (info) VB.inspect(info); return; }
    var wb = ev.target.closest("[data-wish]");
    if (wb && VB.wishlist) {
      var cid = wb.getAttribute("data-wish"), meta = lastCards[cid];
      if (!meta) return;
      var on = VB.wishlist.toggle(meta);
      wb.classList.toggle("on", on);
      wb.setAttribute("aria-pressed", on);
      wb.setAttribute("aria-label", on ? "Remove " + meta.name + " from wishlist" : "Add " + meta.name + " to wishlist");
      wb.title = on ? "On wishlist — click to remove" : "Add to wishlist";
      wb.innerHTML = VB.wishlist.heartSvg(on);
      return;
    }
    var q = ev.target.closest("[data-quick]");
    if (q && !ev.target.closest("a") && canAdd()) { quick(q.getAttribute("data-quick"), q.matches("button") ? q : q.querySelector(".cadd")); return; }
    var o = ev.target.closest("[data-set]"); if (o) { select(o.getAttribute("data-set")); return; }
    var fb = ev.target.closest("[data-filter]");
    if (fb) {
      ui.filter = fb.getAttribute("data-filter"); try { localStorage.setItem(SKEY + ".filter", ui.filter); } catch (err) {}
      render(); var nb = v.querySelector('[data-filter="' + ui.filter + '"]'); if (nb) nb.focus(); return;
    }
    if (ev.target.closest('[data-act="refresh"]')) { select(ui.set, true); return; }
    if (ui.open && !ev.target.closest(".spick")) { ui.open = false; renderPicker(); }
  });
  document.addEventListener("click", function (ev) { if (ui.open && !v.contains(ev.target)) { ui.open = false; renderPicker(); } });
  var started = false;
  VB.registerTab("completion", "completionView", function () { if (!started) { started = true; select(ui.set); } else render(); }, "set-completion");
  VB.completion = { pickPrice: pickPrice, select: select, ui: ui, render: render };
})();
