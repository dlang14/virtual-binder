// Built-in Wishlist binder: separate from owned collection (zero JustTCG requests).
// Prices come from TCGdex public API (cached in browser for 3 days); Cardmarket EUR prices are converted to USD.
(function () {
  "use strict";
  var VB = window.VB; if (!VB) return;
  var $ = VB.$, esc = VB.esc, money = VB.money;
  var API = "https://api.tcgdex.net/v2/en/cards/";
  var FX_URL = "https://api.frankfurter.dev/v1/latest?from=EUR&to=USD";
  var FX_KEY = "virtualBinder.eurUsd.v1", FX_TTL = 86400e3, FX_FALLBACK = 1.08;
  var P_KEY = "virtualBinder.wishlistPrices.v1", P_TTL = 3 * 86400e3;
  var fxPromise = null, priceCache = null, inflight = {}, renderSeq = 0;

  function heartSvg(filled) {
    return filled
      ? '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M8 14s-5.5-3.4-5.5-7.4A3.2 3.2 0 0 1 8 4.4a3.2 3.2 0 0 1 5.5 2.2C13.5 10.6 8 14 8 14z" fill="currentColor"/></svg>'
      : '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M8 13.6s-5.2-3.2-5.2-7A3 3 0 0 1 8 4.7a3 3 0 0 1 5.2 1.9c0 3.8-5.2 7-5.2 7z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>';
  }

  function getStore() {
    return VB.binders ? VB.binders.wishlist() : { shared: false, sharePrices: false, items: [] };
  }
  function putStore(next) {
    return VB.binders ? VB.binders.setWishlist(next) : next;
  }
  function items() { return getStore().items; }
  function settings() { var w = getStore(); return { shared: !!w.shared, sharePrices: !!w.sharePrices }; }
  function setSettings(patch) {
    var w = getStore(), sh = patch && "shared" in patch ? !!patch.shared : w.shared;
    var sp = sh && (patch && "sharePrices" in patch ? !!patch.sharePrices : w.sharePrices);
    putStore({ shared: sh, sharePrices: sp, items: w.items });
    return settings();
  }
  function matchKey(it, id, printing) {
    if (it.id !== id) return false;
    return printing == null ? true : String(it.printing || "").toLowerCase() === String(printing || "").toLowerCase();
  }
  function has(id, printing) {
    if (!id) return false;
    return items().some(function (it) { return matchKey(it, id, printing); });
  }
  function add(item) {
    if (!item || !item.id || !item.name) return false;
    var w = getStore(), pr = String(item.printing || "").trim();
    if (w.items.some(function (it) { return matchKey(it, item.id, pr); })) return false;
    w.items.unshift({
      id: String(item.id).trim(),
      name: String(item.name).trim(),
      setId: String(item.setId || "").trim(),
      setName: String(item.setName || "").trim(),
      number: String(item.number || "").trim(),
      image: String(item.image || "").trim(),
      printing: pr,
      tcgplayerId: String(item.tcgplayerId || "").trim(),
      addedAt: item.addedAt || new Date().toISOString()
    });
    putStore(w);
    return true;
  }
  function remove(id, printing) {
    var w = getStore(), before = w.items.length;
    w.items = w.items.filter(function (it) { return !matchKey(it, id, printing); });
    if (w.items.length !== before) { putStore(w); return true; }
    return false;
  }
  function toggle(item) {
    if (!item || !item.id) return false;
    var pr = item.printing != null ? String(item.printing).trim() : null;
    if (has(item.id, pr)) { remove(item.id, pr); return false; }
    add(item);
    return true;
  }

  // TCGplayer indexes numbers as "GG38/GG70" / "025/198"; promo numbers (SWSH001) stay bare.
  function searchNumber(num, official) {
    var n = String(num || "").trim(), off = parseInt(official, 10);
    if (!n || n.indexOf("/") >= 0 || !(off > 0)) return n;
    var sub = /^(GG|TG|SV|RC|SH|SL)(\d+)$/i.exec(n);
    if (sub) return n + "/" + sub[1] + off;
    if (/^\d+$/.test(n)) {
      var t = String(off);
      if (/^0/.test(n) && t.length < n.length) t = t.padStart(n.length, "0");
      return n + "/" + t;
    }
    return n;
  }
  function tcgplayerUrl(item, pid, official) {
    var id = String(pid || (item && item.tcgplayerId) || "").trim();
    if (/^\d+$/.test(id)) return "https://www.tcgplayer.com/product/" + encodeURIComponent(id);
    var rec = item && item.id ? priceRec(item) : null;
    var off = official || (item && item.setTotal) || (rec && rec.official);
    var q = [item && item.name, searchNumber(item && item.number, off)].filter(Boolean).join(" ").trim() || "pokemon";
    return "https://www.tcgplayer.com/search/pokemon/product?q=" + encodeURIComponent(q);
  }

  function readFx() {
    try {
      var j = JSON.parse(localStorage.getItem(FX_KEY) || "null");
      if (j && typeof j.rate === "number" && j.rate > 0 && Date.now() - j.t < FX_TTL) return j;
    } catch (e) {}
    return null;
  }
  function getEurUsdRate(force) {
    if (!force) {
      var c = readFx();
      if (c) return Promise.resolve(c);
      if (fxPromise) return fxPromise;
    }
    fxPromise = fetch(FX_URL).then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (j) {
        var rate = j && j.rates && typeof j.rates.USD === "number" && j.rates.USD > 0 ? j.rates.USD : FX_FALLBACK;
        var rec = { rate: rate, date: String(j.date || ""), t: Date.now(), fallback: false };
        try { localStorage.setItem(FX_KEY, JSON.stringify(rec)); } catch (e) {}
        return rec;
      }).catch(function () {
        fxPromise = null;
        return readFx() || { rate: FX_FALLBACK, date: "", t: 0, fallback: true };
      });
    return fxPromise;
  }

  function formatUsdPrice(pp, fx) {
    if (!pp || typeof pp.c !== "number" || pp.c <= 0) return null;
    if (pp.cur === "USD" && pp.src === "TCGplayer") {   // a nightly JustTCG price, like the binder's
      return {
        usdCents: pp.c, text: money(pp.c), converted: false, eurText: "",
        source: "TCGplayer NM" + (pp.upd ? " · " + shortDate(pp.upd) : ""),
        title: "TCGplayer price, Near Mint" + (pp.var ? ", " + pp.var : "") + ", via JustTCG" + (pp.upd ? " · " + pp.upd : "") + " (nightly refresh)"
      };
    }
    if (pp.cur === "USD") {
      return {
        usdCents: pp.c, text: money(pp.c), converted: false, eurText: "",
        source: "TCGplayer market" + (pp.cond && pp.upd ? " · " + shortDate(pp.upd) : ""),
        title: (pp.src || "TCGplayer market") + (pp.var ? " (" + pp.var + ")" : "") + " from TCGdex" + (pp.upd ? " · updated " + pp.upd : "")
      };
    }
    var rate = fx && fx.rate > 0 ? fx.rate : FX_FALLBACK;
    var usdCents = Math.round(pp.c * rate);
    var eurText = "€" + (pp.c / 100).toFixed(2);
    return {
      usdCents: usdCents, text: "~" + money(usdCents), converted: true, eurText: eurText,
      source: "Cardmarket · from " + eurText,
      title: (pp.src || "Cardmarket") + " · converted from " + eurText + " (1 EUR = $" + rate.toFixed(4) + (fx && fx.fallback ? " est." : "") + ")" + (pp.upd ? " · updated " + pp.upd : "")
    };
  }

  function loadPriceCache() {
    if (priceCache) return priceCache;
    try { priceCache = JSON.parse(localStorage.getItem(P_KEY) || "{}") || {}; } catch (e) { priceCache = {}; }
    return priceCache;
  }
  function savePriceCache() {
    try {
      var c = loadPriceCache(), now = Date.now(), ks = Object.keys(c);
      ks.forEach(function (k) { if (!c[k] || now - c[k].t >= P_TTL) delete c[k]; });
      localStorage.setItem(P_KEY, JSON.stringify(c));
    } catch (e) {}
  }
  function cachedPrice(cardId) {
    var c = loadPriceCache()[cardId];
    return c && Date.now() - c.t < P_TTL ? c : null;
  }
  // Records cached before `official` was stored are fetched once more.
  function needsFetch(cardId) {
    var c = cachedPrice(cardId);
    return !c || !("official" in c);
  }
  // ---- nightly prices: on the hosted site every build prices the Wishlist at Near Mint like the collection (JustTCG's
  // TCGplayer price, else TCGdex's market price), into the page data (scripts/pricing/wishlist.py). Those win; a card
  // the last build didn't price (added since) shows the browser's own TCGdex lookup until the next one.
  function priceKey(it) { return String((it && it.id) || "") + (it && it.printing ? "|" + it.printing : ""); }
  function nightly(it) { var P = VB.D && VB.D.wishlistPrices; return P ? P[priceKey(it)] || null : null; }
  function priceRec(it) {
    var n = nightly(it), live = it && it.id ? cachedPrice(it.id) : null;
    if (!n) return live;
    return { price: n, pid: n.pid || (live && live.pid) || "", image: (live && live.image) || "", official: live && live.official, nightly: true };
  }
  function needsLookup(it) { return !nightly(it) ? needsFetch(it.id) : (!it.image && needsFetch(it.id)); }   // a nightly price still needs a picture
  var MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function shortDate(d) { var m = /^(\d{4})-(\d\d)-(\d\d)/.exec(String(d || "")); return m ? MON[+m[2] - 1] + " " + (+m[3]) : ""; }
  function pickTcgplayerId(pr, pp) {
    if (pp && pp.pid) return String(pp.pid);
    var tp = (pr && pr.tcgplayer) || {};
    var ks = Object.keys(tp);
    for (var i = 0; i < ks.length; i++) {
      var v = tp[ks[i]];
      if (v && typeof v === "object" && v.productId) return String(v.productId);
    }
    return "";
  }
  function fetchCardPrice(cardId, force) {
    if (!cardId) return Promise.resolve({ price: null, pid: "", image: "" });
    if (!force) {
      var hit = cachedPrice(cardId);
      if (hit && "official" in hit) return Promise.resolve(hit);
      if (inflight[cardId]) return inflight[cardId];
    }
    inflight[cardId] = fetch(API + encodeURIComponent(cardId))
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (j) {
        var pp = VB.completion && VB.completion.pickPrice ? VB.completion.pickPrice(j.pricing) : null;
        var pid = pickTcgplayerId(j.pricing, pp);
        var img = typeof j.image === "string" && /^https:\/\//.test(j.image) ? j.image.replace(/\/(low|high)\.(webp|png|jpg)$/, "") + "/low.webp" : "";
        var off = j.set && j.set.cardCount ? parseInt(j.set.cardCount.official, 10) : 0;
        var rec = { price: pp, pid: pid, image: img, official: off > 0 ? off : 0, t: Date.now() };
        loadPriceCache()[cardId] = rec;
        savePriceCache();
        delete inflight[cardId];
        return rec;
      }).catch(function () {
        delete inflight[cardId];
        return cachedPrice(cardId) || { price: null, pid: "", image: "", failed: true };
      });
    return inflight[cardId];
  }

  function summary() {
    var w = getStore(), n = w.items.length;
    var firstImg = "";
    for (var i = 0; i < n; i++) { if (w.items[i].image) { firstImg = w.items[i].image; break; } }
    return {
      id: "__wishlist__", kind: "wishlist", name: "Wishlist", color: "#C2185B",
      have: n, total: Math.max(n, 1), pct: n ? 1 : 0, valueCents: 0,
      cover: firstImg ? [{ img: firstImg, thumb: firstImg, source: "db" }] : null,
      line: n ? (n + " card" + (n === 1 ? "" : "s") + " wanted") : "Add cards you want",
      go: "wishlist", shared: w.shared, sharePrices: w.sharePrices
    };
  }

  var view = $("wishlistView");
  var loadedFx = { rate: FX_FALLBACK, date: "", fallback: true };

  function cardImgHTML(it, rec) {
    var src = it.image || (rec && rec.image) || "";
    if (!src) return '<div class="noimg">' + VB.placeholder(it.name, it.setName, it.number) + "</div>";
    return '<img loading="lazy" decoding="async" referrerpolicy="no-referrer" src="' + esc(src) + '" alt="' + esc(it.name) +
      '" data-srcs="' + esc(JSON.stringify([{ u: src, s: "db" }])) + '" data-i="0" data-fb-html="' + esc(VB.placeholder(it.name, it.setName, it.number)) + '">';
  }

  function cardHTML(it, idx) {
    var rec = priceRec(it);
    var fmt = rec && rec.price ? formatUsdPrice(rec.price, loadedFx) : null;
    var pid = it.tcgplayerId || (rec && rec.pid) || "";
    var buyUrl = tcgplayerUrl(it, pid);
    var pHtml = !rec ? '<div class="cp none">Loading price…</div>'
      : fmt ? '<div class="cp" title="' + esc(fmt.title) + '">' + esc(fmt.text) + ' <span class="src">' + esc(fmt.source) + "</span></div>"
      : '<div class="cp none" title="No TCGdex price available">—</div>';
    return '<div class="ccard wcard" data-widx="' + idx + '">' +
      '<div class="cimg" data-wzoom="' + idx + '" title="Click for details">' + cardImgHTML(it, rec) + "</div>" +
      (VB.inspectBtn ? VB.inspectBtn('data-wzoom="' + idx + '"', it.name) : "") +   // the same magnifier as everywhere else; opens the same details
      '<button type="button" class="wrm" data-wrm="' + idx + '" aria-label="Remove ' + esc(it.name) + ' from wishlist" title="Remove from wishlist">×</button>' +
      '<div class="cn" title="' + esc(it.name) + '">' + esc(it.name) + "</div>" +
      '<div class="cs">' + esc(it.setName || it.setId || "Unknown set") + (it.number ? " · #" + esc(it.number) : "") +
      (it.printing ? ' · <span class="wpr">' + esc(it.printing) + "</span>" : "") + "</div>" +
      pHtml +
      '<div class="cl wact"><a href="' + esc(buyUrl) + '" target="_blank" rel="noopener noreferrer">Buy on TCGplayer ↗</a></div></div>';
  }

  function totalSummary(list) {
    var sum = 0, priced = 0, loading = 0, nights = 0;
    list.forEach(function (it) {
      var rec = priceRec(it);
      if (rec && rec.nightly) nights++;
      if (!rec) { loading++; return; }
      var fmt = rec.price ? formatUsdPrice(rec.price, loadedFx) : null;
      if (fmt) { sum += fmt.usdCents; priced++; }
    });
    if (!list.length) return "0 cards";
    var parts = [list.length + " card" + (list.length === 1 ? "" : "s")];
    if (loading) parts.push("Loading prices (" + (list.length - loading) + "/" + list.length + ")…");
    else if (priced) parts.push("Est. " + money(sum) + " USD (" + (nights ? "nightly prices, Near Mint" : "TCGdex market") + (priced < list.length ? " · " + (list.length - priced) + " unpriced" : "") + ")");
    else parts.push("No prices available");
    return parts.join(" · ");
  }

  function render(forcePrices) {
    if (!view) return;
    var w = getStore(), list = w.items, sm = summary();
    var thumb = sm.cover && sm.cover[0] ? (sm.cover[0].thumb || sm.cover[0].img) : "";
    view.innerHTML = '<nav class="crumb"><a href="#binders" data-go="binders">Binders</a><span>/</span><b>Wishlist</b></nav>' +
      '<div class="bhead"><div class="bh-l"><span class="bthumb wthumb" style="--bc:' + sm.color + '">' +
      (thumb ? '<img src="' + esc(thumb) + '" alt="">' : '<span class="wthumb-ic">' + heartSvg(true) + "</span>") + "</span>" +
      '<div><h1 class="title">Wishlist' + (window.VB_HOSTED && w.shared ? ' <span class="share-pill">Shared</span>' : "") + '</h1>' +
      '<p class="subl" id="wishSub">' + esc(totalSummary(list)) + "</p></div></div>" +
      '<div class="bh-r">' +
      '<button type="button" class="btn primary" data-wact="add">+ Add to wishlist</button>' +
      (window.VB_HOSTED ? '<span class="share-ctl"><label class="share-opt"><input type="checkbox" data-wshare="binder"' + (w.shared ? " checked" : "") + "> Share wishlist</label>" +
        (w.shared ? '<label class="share-opt"><input type="checkbox" data-wshare="prices"' + (w.sharePrices ? " checked" : "") + "> Share prices as well?</label>" : "") + "</span>" : "") +
      (list.some(function (it) { return !nightly(it); }) ? '<button type="button" class="btn" data-wact="refresh" title="Fetch fresh TCGdex prices and EUR→USD rate for cards the nightly refresh hasn\u2019t priced yet">Refresh prices</button>' : "") +
      "</div></div>" +
      (list.length
        ? '<div class="cgrid wgrid">' + list.map(cardHTML).join("") + '</div>' +
          '<p class="vsub">' + (VB.D && VB.D.wishlistPrices
            ? "Wishlist cards are separate from your collection and priced at Near Mint (NM) in the nightly refresh (3 AM Eastern), the same TCGplayer prices as your binder; where TCGplayer has none, TCGdex\u2019s market price stands in. A card added since the last refresh shows TCGdex\u2019s market price until the next one."
            : "Wishlist cards are separate from your collection and assume Near Mint (NM). Market prices come from TCGdex (zero JustTCG API requests); Cardmarket EUR prices are converted to USD automatically.") + "</p>"
        : '<div class="bempty"><h2>Your wishlist is empty</h2><p>Save cards you are hunting for without affecting your collection totals or set completion counts.</p>' +
          '<div class="bempty-row"><button type="button" class="btn primary" data-wact="add">+ Add cards to wishlist</button>' +
          '<button type="button" class="btn" data-go="completion">Browse Set completion</button></div>' +
          '<p class="hint">You can also add cards from Set completion, gray unowned slots, and Friends\u2019 shared binders.</p></div>');
    if (list.length) loadPrices(list, !!forcePrices);
  }

  function loadPrices(list, force) {
    var seq = ++renderSeq;
    getEurUsdRate(force).then(function (fx) {
      if (seq !== renderSeq) return;
      loadedFx = fx;
      var need = list.filter(function (it) { return force ? !nightly(it) : needsLookup(it); });
      if (!need.length) {
        updateDom(list);
        return;
      }
      var i = 0, workers = [];
      for (var k = 0; k < Math.min(6, need.length); k++) {
        workers.push((function next() {
          if (i >= need.length || seq !== renderSeq) return Promise.resolve();
          var it = need[i++];
          return fetchCardPrice(it.id, force).then(function () {
            if (seq !== renderSeq) return;
            updateDom(list);
            return next();
          });
        })());
      }
      return Promise.all(workers);
    });
  }

  function updateDom(list) {
    if (!view || view.hidden) return;
    var sub = $("wishSub"); if (sub) sub.textContent = totalSummary(list);
    var grid = view.querySelector(".wgrid");
    if (grid) grid.innerHTML = list.map(cardHTML).join("");
  }

  function openZoom(it) {
    var rec = priceRec(it);
    var src = it.image || (rec && rec.image) || "";
    // The large picture from whichever source it came from (TCGdex, the Pokémon TCG API, TCGplayer), else the small one
    var big = VB.bigImg ? VB.bigImg(src) : src.replace("/low.webp", "/high.webp");
    VB.setZoomImg(src ? (big !== src ? [{ img: big, thumb: src, source: "db" }] : []).concat([{ img: src, thumb: src, source: "db" }]) : [], null);
    var fmt = rec && rec.price ? formatUsdPrice(rec.price, loadedFx) : null;
    var pid = it.tcgplayerId || (rec && rec.pid) || "";
    var buyUrl = tcgplayerUrl(it, pid);
    $("zoomInfo").innerHTML = "<h3>" + esc(it.name) + (it.printing ? ' <span class="var">· ' + esc(it.printing) + "</span>" : "") + "</h3>" +
      "<div>" + esc(it.setName || it.setId || "Unknown set") + (it.number ? " · #" + esc(it.number) : "") + " · Wishlist (NM)</div>" +
      '<dl><dt>' + (rec && rec.nightly && rec.price.src === "TCGplayer" ? "Price" : "Market price") + '</dt><dd id="wishZoomPrice">' + (fmt ? esc(fmt.text) + " · " + esc(fmt.source) : rec ? "No price available" : "Looking up on TCGdex…") + "</dd>" +
      (rec && rec.nightly && rec.price.var ? "<dt>Printing</dt><dd>" + esc(rec.price.var) + "</dd>" : "") + "</dl>" +
      '<div class="zact"><a class="btn primary" id="wishZoomBuy" href="' + esc(buyUrl) + '" target="_blank" rel="noopener noreferrer">Buy on TCGplayer ↗</a>' +
      '<button type="button" class="btn" data-wish-rm-zoom="' + esc(it.id) + '" data-wish-pr="' + esc(it.printing || "") + '">Remove from wishlist</button></div>';
    $("zoom").hidden = false;
    if (!(rec && rec.nightly) && needsFetch(it.id)) {
      Promise.all([getEurUsdRate(), fetchCardPrice(it.id)]).then(function (res) {
        loadedFx = res[0];
        var r2 = res[1], el = $("wishZoomPrice"), a = $("wishZoomBuy");
        if (!el) return;
        var f2 = r2.price ? formatUsdPrice(r2.price, loadedFx) : null;
        el.textContent = f2 ? f2.text + " · " + f2.source : "No TCGdex price available";
        if (a) a.href = tcgplayerUrl(it, r2.pid, r2.official);
      });
    }
  }

  if (view) {
    view.addEventListener("click", function (ev) {
      var act = ev.target.closest("[data-wact]");
      if (act) {
        var a = act.getAttribute("data-wact");
        if (a === "add") {
          if (VB.manage && VB.manage.openAdd) VB.manage.openAdd("wishlist");
          else VB.go("add");
        } else if (a === "refresh") {
          render(true);
        }
        return;
      }
      var rm = ev.target.closest("[data-wrm]");
      if (rm) {
        var it = items()[+rm.getAttribute("data-wrm")];
        if (it) { remove(it.id, it.printing); render(); }
        return;
      }
      var zm = ev.target.closest("[data-wzoom]");
      if (zm) {
        var it2 = items()[+zm.getAttribute("data-wzoom")];
        if (it2) openZoom(it2);
      }
    });
    view.addEventListener("change", function (ev) {
      var sh = ev.target.getAttribute("data-wshare");
      if (!sh) return;
      if (sh === "binder") setSettings({ shared: ev.target.checked, sharePrices: ev.target.checked ? settings().sharePrices : false });
      else if (sh === "prices") setSettings({ sharePrices: ev.target.checked });
      render();
    });
  }

  $("zoomInfo").addEventListener("click", function (ev) {
    var rm = ev.target.closest("[data-wish-rm-zoom]");
    if (rm) {
      ev.stopPropagation();
      remove(rm.getAttribute("data-wish-rm-zoom"), rm.getAttribute("data-wish-pr"));
      $("zoom").hidden = true;
      if (view && !view.hidden) render();
    }
  });

  VB.registerTab("wishlist", "wishlistView", function () { render(false); }, "wishlist");
  if (VB.onData) VB.onData(function () { if (view && !view.hidden) render(false); });   // rebuilt page data: its nightly prices
  VB.wishlist = {
    items: items, has: has, add: add, remove: remove, toggle: toggle,
    settings: settings, setSettings: setSettings, summary: summary,
    tcgplayerUrl: tcgplayerUrl, getEurUsdRate: getEurUsdRate, formatUsdPrice: formatUsdPrice,
    fetchCardPrice: fetchCardPrice, cachedPrice: cachedPrice, needsFetch: needsFetch, heartSvg: heartSvg, render: render, priceKey: priceKey
  };
})();
