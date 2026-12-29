// Hosted site only: trades between friends (the server side is hosted/vb_hosted/trades.py).
// The Trades tab shows one of three tabs at a time (Active, Accepted, Declined), with a colored pill per trade, and a red
// count on the tab, in the browser tab's title and as a short message when something new needs you. A trade opens to its
// offer, accept / change / decline, and the hand-over step. The builder lists your cards beside a friend's shared cards,
// each filterable by set (with your completion of it), searchable and sortable, with prices and both totals as you go.
// Any card can be inspected (VB.inspect in app.js).
// Routes: #trades, #trades/<id>, #trades/new (pick a person), #trades/new:<owner id>, #trades/counter:<id>.
(function () {
  "use strict";
  var VB = window.VB, view = document.getElementById("tradesView");
  if (!VB || !window.VB_HOSTED || !view) return;
  var D = VB.D, esc = VB.esc, money = VB.money;
  var TITLE = document.title, POLL_MS = 60000, EVEN = 0.05;

  function api(method, path, body) {
    return window.fetch(path, { method: method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { if (!r.ok) { var e = new Error(j.error || "request failed (" + r.status + ")"); e.status = r.status; throw e; } return j; }); });
  }
  var cap = function (s) { s = String(s || ""); return s.charAt(0).toUpperCase() + s.slice(1); };
  var plural = function (n, w) { return n + " " + w + (n === 1 ? "" : "s"); };
  var MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function ago(sec) {
    if (!sec) return "";
    var d = Date.now() / 1000 - sec;
    if (d < 60) return "just now";
    if (d < 3600) return plural(Math.floor(d / 60), "minute") + " ago";
    if (d < 86400) return plural(Math.floor(d / 3600), "hour") + " ago";
    if (d < 172800) return "yesterday";
    var t = new Date(sec * 1000); return MON[t.getMonth()] + " " + t.getDate();
  }
  // The verdict, from your side, measured against what you give: within 5% either way is even (blue); getting at least 5%
  // more is in your favor (green); giving more than 5% more is against you (red). The bars and pills use the same colors.
  function fair(give, get, who) {
    if (!give && !get) return { label: "Add cards to both sides", cls: "", text: "" };
    if (!give) return { label: "In your favor", cls: "you", text: "You get " + money(get) + " and give nothing" };
    if (!get) return { label: "In " + who + "\u2019s favor", cls: "them", text: "You give " + money(give) + " and get nothing" };
    var diff = get - give, pct = diff / give, cls = pct >= EVEN ? "you" : pct < -EVEN ? "them" : "even";
    return { label: cls === "even" ? "About even" : cls === "you" ? "In your favor" : "In " + who + "\u2019s favor", cls: cls,
      text: diff === 0 ? "Exactly even" : (diff > 0 ? "You get " : "You give ") + money(Math.abs(diff)) + " more (" + Math.round(Math.abs(pct) * 100) + "%)" };
  }
  function bar(g, r, f) {   // what you give in gray, what you get in the verdict's color
    return '<div class="tr-bar ' + (f.cls || "") + '" aria-hidden="true"><i style="width:' + (g + r ? 100 * g / (g + r) : 50) + '%"></i><i style="width:' + (g + r ? 100 * r / (g + r) : 50) + '%"></i></div>';
  }
  // Inspecting a card in a trade: its picture large, its condition, price and copies (VB.inspect in app.js)
  function inspectItem(it, owner, count) {
    VB.inspect({ name: it.name, variant: it.variant, set: it.setName, number: it.number, rarity: it.rarity, images: it.images,
      rows: [["Condition", wearText(it)], ["Price", money(it.unitCents) + (count > 1 ? " each · " + money(it.unitCents * count) + " for " + count : "")],
        ["In this trade", count ? String(count) : ""], ["Copies", it.qty > 1 ? String(it.qty) : ""], ["Owner", owner]] });
  }
  function wearText(it) { return it.graded ? it.grade : VB.WEAR[it.wear] || "Near Mint"; }
  function img(it) { return VB.imgTag(it.images || [], { alt: it.name, lazy: true, fbHtml: VB.placeholder(it.name, it.setName, it.number) }); }
  function thumbs(lines) {
    return '<span class="tr-thumbs" aria-hidden="true">' + lines.slice(0, 4).map(function (l) {
      var src = l.images && l.images[0] ? (l.images[0].thumb || l.images[0].img) : "";
      return src ? '<img loading="lazy" src="' + esc(src) + '" alt="">' : '<i></i>';
    }).join("") + "</span>";
  }
  var lineCents = function (l) { return (l.unitCents || 0) * (l.count || 1); };
  var names = function (lines) { return lines.map(function (l) { return (l.count > 1 ? l.count + "× " : "") + l.name; }).join(", "); };

  // ---- the red count: polled, on the tab, on More (phones), in the title; a message when something new needs you ----
  var S = { list: null, needs: null, latest: 0, seen: null, timer: null };
  function setBadge(n) {
    S.needs = n;
    var tab = document.querySelector('.tabs button[data-tab="trades"]'), more = document.querySelector(".tabs .more");
    [tab, more].forEach(function (b) { if (b) { if (n) b.setAttribute("data-badge", n > 99 ? "99+" : String(n)); else b.removeAttribute("data-badge"); } });
    if (tab) tab.setAttribute("aria-label", "Trades" + (n ? ", " + plural(n, "trade") + " need you" : ""));
    document.title = (n ? "(" + n + ") " : "") + TITLE;
  }
  function poll() {
    clearTimeout(S.timer);
    S.timer = setTimeout(poll, POLL_MS);
    if (document.hidden) return Promise.resolve();
    return api("GET", "/api/trades/count").then(function (c) {
      setBadge(c.needsYou || 0);
      if ((c.updatedAt || 0) > S.latest) { S.latest = c.updatedAt || 0; return loadList(true); }
    }).catch(function (e) { console.warn("trades not checked:", e.message); });
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden) poll(); });
  function loadList(fromPoll) {
    return api("GET", "/api/trades").then(function (out) {
      var before = S.list, firstLoad = S.seen === null;
      S.list = out.trades || [];
      setBadge(out.needsYou || 0);
      S.latest = Math.max(S.latest, S.list.reduce(function (a, t) { return Math.max(a, t.updatedAt); }, 0));
      if (!firstLoad && before) notice(before, S.list);
      S.seen = Date.now() / 1000;
      if (onTrades() && !B && !openId()) renderList();
      if (onTrades() && openId() && detail.data) { var fresh = S.list.filter(function (t) { return t.id === detail.data.id; })[0]; if (fresh && fresh.updatedAt > detail.data.updatedAt) { detail.data = fresh; renderDetail(); } }
      return S.list;
    }).catch(function (e) { if (!fromPoll) throw e; console.warn("trades not loaded:", e.message); });
  }
  // What changed since the last look: a new offer, a changed one, a friend handing over, a finished trade.
  function notice(before, after) {
    var old = {}; before.forEach(function (t) { old[t.id] = t; });
    var msg = null;
    after.forEach(function (t) {
      var o = old[t.id];
      if (o && o.updatedAt === t.updatedAt) return;
      if (t.status === "completed" && (!o || o.status !== "completed")) { refreshBinder(); msg = msg || [t, "Your trade with " + t.friend.name + " is done. The cards are moving into your binder."]; return; }
      if (!t.needsYou || (o && o.needsYou)) return;
      var text = t.status === "offered" ? (t.counterOf ? t.friend.name + " sent back a changed offer" : t.friend.name + " sent you a trade offer")
        : t.handed.them && !t.handed.you ? t.friend.name + " handed over their cards. Tap when you\u2019ve handed over yours." : "A trade with " + t.friend.name + " needs you";
      msg = [t, text];
    });
    if (msg) toast(msg[1], msg[0]);
  }
  var toastTimer = null;
  function toast(text, t) {
    var el = document.getElementById("trToast");
    if (!el) { document.body.insertAdjacentHTML("beforeend", '<div id="trToast" class="tr-toast" role="status" hidden></div>'); el = document.getElementById("trToast"); }
    var sub = t ? (t.youGet.length || t.youGive.length ? "You\u2019d get " + money(t.getCents) + " for " + money(t.giveCents) + " \u00b7 " + fair(t.giveCents, t.getCents, t.friend.name).label : "") : "";
    el.innerHTML = '<button type="button" class="tr-toast-x" data-toast-x aria-label="Close">\u00d7</button><b>' + esc(text) + "</b>" + (sub && t.status !== "completed" ? "<span>" + esc(sub) + "</span>" : "") +
      '<span class="tr-tact">' + (t ? '<button type="button" class="btn primary sm" data-go="trades/' + esc(t.id) + '">Open</button>' : "") +
      (t ? '<button type="button" class="btn sm" data-toast-x>Later</button>' : "") + "</span>";
    el.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { el.hidden = true; }, 10000);
  }
  document.addEventListener("click", function (ev) {
    var el = document.getElementById("trToast");
    if (el && !el.hidden && (ev.target.closest("[data-toast-x]") || ev.target.closest("#trToast [data-go]"))) el.hidden = true;
  });
  // After cards move, the server rebuilds both binders; wait for this person's build, then show the new data.
  function refreshBinder(n) {
    n = n || 0;
    setTimeout(function () {
      api("GET", "/api/build/status").then(function (s) {
        if (s.state === "running" && n < 90) return refreshBinder(n + 1);
        return VB.refreshData();
      }).catch(function () { if (n < 90) refreshBinder(n + 1); });
    }, n ? 2000 : 1500);
  }

  // ---- routing inside the tab ----
  var cur = null, detail = { id: null, data: null, err: "" }, B = null;
  function onTrades() { return !view.hidden; }
  function openId() { return cur && /^[a-f0-9]{16}$/.test(cur) ? cur : null; }
  function show(arg) {
    cur = arg || null;
    if (!arg) { B = null; renderList(); if (!S.list) loadList().then(renderList, function (e) { listError(e); }); return; }
    if (arg === "new") { B = null; renderPeople(); return; }
    var m = /^new:([a-f0-9]{16})$/.exec(arg);
    if (m) { if (!B || B.friend.ownerId !== m[1] || B.counterOf) startBuilder(m[1], null); else renderBuilder(); return; }
    m = /^counter:([a-f0-9]{16})$/.exec(arg);
    if (m) { if (!B || B.counterOf !== m[1]) startCounter(m[1]); else renderBuilder(); return; }
    if (openId()) { B = null; openDetail(arg); return; }
    VB.go("trades", null);
  }

  // ---- the list: three tabs, one shown at a time ----
  // Active: open offers, yours and theirs. Accepted: swapping in person, and finished trades. Declined: declined,
  // cancelled, and offers replaced by a changed one.
  var TABS = [["active", "Active", ["offered"]], ["accepted", "Accepted", ["accepted", "completing", "completed"]],
    ["declined", "Declined", ["declined", "cancelled", "countered"]]];
  var HINTS = { active: "Offers waiting on you or on your friend. Ones that need you come first.",
    accepted: "Meet up and swap the cards, then each tap \u201cI\u2019ve handed over mine\u201d. Finished trades stay here.",
    declined: "Declined and cancelled trades, and offers that were changed and sent back." };
  var tab = null;   // the tab on screen; first visit: the first one with something that needs you
  function head() {
    return '<div class="phead"><div><h1 class="title">Trades</h1><p class="subl">Offers between you and your friends. Cards move between binders once you both mark your side handed over.</p></div>' +
      '<button type="button" class="btn primary tr-new" data-go="trades/new">New trade</button></div>';
  }
  function listError(e) { view.innerHTML = head() + '<p class="vb-err" role="alert">Couldn\u2019t load your trades: ' + esc(e.message) + "</p>"; }
  // Cards you've put in more than one open trade: whichever finishes first takes them.
  function overlaps(list) {
    var by = {}, out = {};
    list.forEach(function (t) { if (t.status === "offered" || t.status === "accepted") t.youGive.forEach(function (l) { (by[l.key] = by[l.key] || []).push(t); }); });
    Object.keys(by).forEach(function (k) {
      if (by[k].length < 2) return;
      by[k].forEach(function (t) {
        var others = by[k].filter(function (x) { return x !== t; }).map(function (x) { return x.friend.name; });
        var name = t.youGive.filter(function (l) { return l.key === k; })[0].name;
        (out[t.id] = out[t.id] || []).push(name + " is also in your trade with " + others.join(" and ") + ". Whichever finishes first takes it.");
      });
    });
    return out;
  }
  // One color per kind of state, so they're easy to tell apart (hosted.css .tr-pill.*)
  function pill(t) {
    var p = t.status === "offered" ? (t.youSent ? (t.counterOf ? ["Changed offer sent", "sent"] : ["Offer sent", "sent"]) : t.counterOf ? ["Changed offer", "changed"] : ["New offer", "new"])
      : t.status === "accepted" ? (t.handed.them && !t.handed.you ? [t.friend.name + " handed over", "handed"] : t.handed.you && !t.handed.them ? ["You handed over", "waiting"] : ["Accepted", "accepted"])
      : t.status === "completing" ? ["Moving cards", "new"] : t.status === "completed" ? ["Completed", "done"]
      : t.status === "declined" ? ["Declined", "declined"] : t.status === "cancelled" ? ["Cancelled", "cancelled"] : t.status === "countered" ? ["Countered", "countered"]
      : [cap(t.status), "cancelled"];
    return '<span class="tr-pill ' + p[1] + '">' + esc(p[0]) + "</span>";
  }
  function when(t) {
    var e = (t.events || [])[t.events.length - 1] || {}, by = e.by === "you" ? "You" : t.friend.name;
    var what = { offered: "sent an offer", countered: "sent back a changed offer", accepted: "accepted", declined: "declined", cancelled: "cancelled",
      handed: "handed over their cards", completed: "finished the trade" }[e.kind] || "updated this";
    if (e.kind === "handed" && e.by === "you") what = "handed over your cards";
    return by + " " + what + " \u00b7 " + ago(t.updatedAt);
  }
  function rowHTML(t, warn) {
    var f = fair(t.giveCents, t.getCents, t.friend.name), act = "";
    if (t.status === "offered" && !t.youSent) act = '<button type="button" class="btn primary" data-go="trades/' + esc(t.id) + '">Review offer</button>';
    else if (t.status === "accepted" && !t.handed.you) act = '<button type="button" class="btn primary" data-go="trades/' + esc(t.id) + '">Hand over</button>';
    else if (t.status === "completing") act = '<button type="button" class="btn primary" data-go="trades/' + esc(t.id) + '">Finish</button>';
    else act = '<button type="button" class="btn" data-go="trades/' + esc(t.id) + '">Open</button>';
    var side = function (label, lines, c) {
      return '<div class="tr-side">' + thumbs(lines) + '<div class="tr-sidet"><span>' + label + " \u00b7 <b>" + money(c) + "</b></span>" +
        '<span class="tr-names">' + esc(lines.length ? names(lines) : "Nothing") + "</span></div></div>";
    };
    return '<div class="tr-row"><div class="tr-who"><span class="tr-av" style="--bc:' + VB.colorFor("friend:" + t.friend.ownerId) + '" aria-hidden="true">' + esc(t.friend.name.charAt(0).toUpperCase()) + "</span>" +
      '<div><div class="tr-wl"><b>' + esc(t.friend.name) + "</b>" + pill(t) + '</div><span class="tr-when">' + esc(when(t)) + "</span></div></div>" +
      '<div class="tr-trade">' + side(t.status === "completed" ? "You gave" : "You give", t.youGive, t.giveCents) + side(t.status === "completed" ? "You got" : "You get", t.youGet, t.getCents) +
      '<span class="tr-fair ' + f.cls + '">' + esc(f.label) + "</span></div>" +
      '<div class="tr-act">' + act + "</div>" +
      (t.problem ? '<p class="tr-warn">' + esc(t.problem) + "</p>" : "") +
      (warn || []).map(function (w) { return '<p class="tr-warn">' + esc(w) + "</p>"; }).join("") + "</div>";
  }
  function inTab(t, k) { return TABS.filter(function (x) { return x[0] === k; })[0][2].indexOf(t.status) >= 0; }
  function renderList() {
    if (cur) return;
    if (!S.list) { view.innerHTML = head() + '<p class="muted">Loading your trades\u2026</p>'; return; }
    var warn = overlaps(S.list);
    if (!tab) tab = (TABS.filter(function (x) { return S.list.some(function (t) { return t.needsYou && inTab(t, x[0]); }); })[0] || TABS[0])[0];
    var rows = S.list.filter(function (t) { return inTab(t, tab); });
    rows.sort(function (a, b) { return (b.needsYou - a.needsYou) || (b.updatedAt - a.updatedAt); });   // what needs you first
    var tabs = '<div class="tr-tabs" role="tablist" aria-label="Trades">' + TABS.map(function (x) {
      var all = S.list.filter(function (t) { return inTab(t, x[0]); }), needs = all.filter(function (t) { return t.needsYou; }).length, on = x[0] === tab;
      return '<button type="button" role="tab" id="trTab-' + x[0] + '" data-ttab="' + x[0] + '" aria-selected="' + on + '" aria-controls="trPanel" tabindex="' + (on ? 0 : -1) + '" class="' + (on ? "on" : "") + '">' +
        esc(x[1]) + (needs ? '<span class="tr-n hot" aria-label="' + plural(needs, "trade") + ' need you">' + needs + "</span>" : '<span class="tr-n">' + all.length + "</span>") + "</button>";
    }).join("") + "</div>";
    view.innerHTML = head() + (S.list.length ? tabs + '<section class="tr-sec" id="trPanel" role="tabpanel" aria-labelledby="trTab-' + tab + '"><p class="muted tr-hint">' + esc(HINTS[tab]) + "</p>" +
        (rows.length ? rows.map(function (t) { return rowHTML(t, warn[t.id]); }).join("") : '<p class="muted tr-none">Nothing here right now.</p>') + "</section>"
      : '<div class="bempty"><h2>No trades yet</h2><p>Pick a friend, put cards from your binders next to cards from theirs, and send an offer. Prices show on every card, so you can see whether it\u2019s even.</p>' +
      '<p><button type="button" class="btn primary" data-go="trades/new">Start a trade</button></p></div>') +
      '<p class="caption-line">Prices are TCGplayer market prices at each card\u2019s condition. A trade keeps the prices from the day it was offered.</p>';
  }

  // ---- picking who to trade with ----
  function renderPeople() {
    view.innerHTML = '<nav class="crumb"><a href="#trades" data-go="trades">Trades</a><span>/</span><b>New trade</b></nav><h1 class="title">Who do you want to trade with?</h1><p class="muted">Loading\u2026</p>';
    Promise.all([api("GET", "/api/trades/people"), api("GET", "/api/friends/binders")]).then(function (r) {
      if (cur !== "new") return;
      var shared = {}; (r[1].binders || []).forEach(function (b) { if (!b.mine && !b.isWishlist) shared[b.ownerId] = (shared[b.ownerId] || 0) + 1; });
      var people = r[0].people || [];
      view.innerHTML = '<nav class="crumb"><a href="#trades" data-go="trades">Trades</a><span>/</span><b>New trade</b></nav>' +
        '<div class="phead"><div><h1 class="title">Who do you want to trade with?</h1><p class="subl">You can ask for cards in a friend\u2019s shared binders, and offer any of yours.</p></div></div>' +
        (people.length ? '<div class="tr-people">' + people.map(function (p) {
          var n = shared[p.ownerId] || 0;
          return '<button type="button" class="tr-person" data-go="trades/new:' + esc(p.ownerId) + '"><span class="tr-av" style="--bc:' + VB.colorFor("friend:" + p.ownerId) + '" aria-hidden="true">' + esc(p.name.charAt(0).toUpperCase()) + "</span>" +
            '<span><b>' + esc(p.name) + '</b><span class="muted">' + (n ? plural(n, "shared binder") : "No shared binders yet") + "</span></span></button>";
        }).join("") + "</div>" : '<p class="empty-msg">Nobody else is on the site yet.</p>');
    }).catch(function (e) { if (cur === "new") view.innerHTML += '<p class="vb-err" role="alert">' + esc(e.message) + "</p>"; });
  }

  // ---- one trade ----
  function openDetail(id) {
    var known = (S.list || []).filter(function (t) { return t.id === id; })[0];
    if (detail.id !== id) detail = { id: id, data: known || null, err: "", busy: false, msg: "" };
    renderDetail();
    api("GET", "/api/trades/" + id).then(function (t) { if (detail.id !== id) return; detail.data = t; detail.err = ""; renderDetail(); })
      .catch(function (e) { if (detail.id !== id) return; detail.err = e.status === 404 ? "This trade isn\u2019t yours, or it doesn\u2019t exist." : e.message; renderDetail(); });
  }
  function lineHTML(l, i, side) {   // the picture is a button: it inspects the card
    return '<div class="tr-line"><button type="button" class="tr-limg vslot own' + VB.pcCls(l.images) + '" data-linsp="' + side + ":" + i + '" aria-label="Inspect ' + esc(l.name) + '" title="Inspect">' +
      img(l) + '<span class="insp sm" aria-hidden="true">' + '<svg viewBox="0 0 24 24"><circle cx="10.5" cy="10.5" r="6"/><path d="M15 15l5 5"/></svg></span></button>' +
      '<div class="tr-lt"><b>' + (l.count > 1 ? l.count + "\u00d7 " : "") + esc(l.name) + (l.variant ? ' <span class="var">\u00b7 ' + esc(l.variant) + "</span>" : "") + "</b>" +
      "<span>" + esc(l.setName) + (l.number ? " #" + esc(l.number) : "") + (l.rarity ? " \u00b7 " + esc(l.rarity) : "") + "</span></div>" +
      '<div class="tr-lp"><b>' + money(lineCents(l)) + "</b><span>" + esc(wearText(l)) + (l.count > 1 ? " \u00b7 " + money(l.unitCents) + " each" : "") + "</span></div></div>";
  }
  function steps(t) {
    var e = function (k) { return (t.events || []).filter(function (x) { return x.kind === k; }); };
    var off = e("offered").concat(e("countered"))[0], acc = e("accepted")[0], n = (t.handed.you ? 1 : 0) + (t.handed.them ? 1 : 0);
    var list = [["Offered", off ? (off.by === "you" ? "You" : t.friend.name) + ", " + ago(off.at) : "", true],
      ["Accepted", acc ? (acc.by === "you" ? "You" : t.friend.name) + ", " + ago(acc.at) : "", t.status !== "offered"],
      [n === 2 ? "Both handed over" : "Handed over \u00b7 " + n + " of 2", n ? [t.handed.them ? t.friend.name + " \u2713" : "", t.handed.you ? (t.handed.them ? "you" : "You") + " \u2713" : ""].filter(Boolean).join(", ") : "When you\u2019ve swapped", n > 0],
      ["Cards moved", t.status === "completed" ? ago(t.completedAt) : t.status === "completing" ? "Moving now" : "When you both tap", t.status === "completed"]];
    return '<ol class="tr-steps">' + list.map(function (s) { return '<li class="' + (s[2] ? "on" : "") + '"><i></i><b>' + esc(s[0]) + "</b><span>" + esc(s[1]) + "</span></li>"; }).join("") + "</ol>";
  }
  function renderDetail() {
    var t = detail.data;
    var crumb = '<nav class="crumb"><a href="#trades" data-go="trades">Trades</a><span>/</span><b>' + (t ? "Trade with " + esc(t.friend.name) : "Trade") + "</b></nav>";
    if (!t) { view.innerHTML = crumb + (detail.err ? '<div class="bempty"><h2>Trade unavailable</h2><p>' + esc(detail.err) + "</p></div>" : '<p class="muted">Loading\u2026</p>'); return; }
    var f = fair(t.giveCents, t.getCents, t.friend.name), total = t.giveCents + t.getCents, act = "", busy = detail.busy ? " disabled" : "";
    var handing = t.status === "accepted" || t.status === "completing";   // then the hand-over step comes first
    if (t.status === "offered" && !t.youSent) act = '<div class="tr-acts"><button type="button" class="btn" data-tact="decline"' + busy + ">Decline</button>" +
      '<button type="button" class="btn" data-go="trades/counter:' + esc(t.id) + '"' + busy + ">Change it</button>" +
      '<button type="button" class="btn primary" data-tact="accept"' + busy + ">Accept</button></div>";
    else if (t.status === "offered") act = '<div class="tr-acts"><button type="button" class="btn" data-tact="cancel"' + busy + ">Cancel offer</button>" +
      '<button type="button" class="btn" data-go="trades/counter:' + esc(t.id) + '"' + busy + ">Change offer</button></div>";
    else if (t.status === "accepted" || t.status === "completing") {
      var who = function (label, at, me) {
        return '<div class="tr-hand' + (at ? " ok" : "") + '"><i aria-hidden="true"></i><div><b>' + esc(label) + "</b><span>" + (at ? "Handed over \u00b7 " + esc(ago(at)) : me ? "Not yet" : "Not yet") + "</span></div></div>";
      };
      act = '<section class="tr-box"><h2>Handing over</h2><p class="muted">Swap the cards in person, then each tap below. The cards move between your binders once you\u2019ve both tapped.</p>' +
        '<div class="tr-hands">' + who(t.friend.name, t.handed.them, false) + who("You", t.handed.you, true) + "</div>" +
        (t.status === "completing" ? '<div class="tr-acts"><button type="button" class="btn primary" data-tact="handed-over"' + busy + ">Finish moving the cards</button></div>"
          : !t.handed.you ? '<div class="tr-acts"><button type="button" class="btn primary" data-tact="handed-over"' + busy + ">I\u2019ve handed over my cards</button>" +
            '<span class="muted">' + (t.handed.them ? "This moves the cards: you can\u2019t take it back." : "You can\u2019t take this back once you\u2019ve both tapped.") +
            ' If something\u2019s off, <button type="button" class="link" data-tact="cancel"' + busy + ">cancel the trade</button>.</span></div>"
          : '<div class="tr-acts"><span class="muted">Waiting for ' + esc(t.friend.name) + ' to tap. <button type="button" class="link" data-tact="cancel"' + busy + ">Cancel the trade</button></span></div>") + "</section>";
    }
    var status = t.status === "completed" ? '<p class="tr-ok" role="status"><b>Trade complete.</b> The cards moved between your binders.</p>'
      : t.status === "declined" ? '<p class="tr-note-s">' + (t.youSent ? esc(t.friend.name) + " declined this offer." : "You declined this offer.") + "</p>"
      : t.status === "cancelled" ? '<p class="tr-note-s">This trade was cancelled.</p>'
      : t.status === "countered" ? '<p class="tr-note-s">This offer was changed and sent back. <a href="#trades/' + esc(t.replacedBy || "") + '" data-go="trades/' + esc(t.replacedBy || "") + '">See the new offer</a>.</p>' : "";
    view.innerHTML = crumb +
      '<div class="phead"><div><h1 class="title">Trade with ' + esc(t.friend.name) + " " + pill(t) + '</h1><p class="subl">' + esc(when(t)) + "</p></div></div>" +
      (t.status !== "offered" && t.status !== "declined" && t.status !== "countered" ? steps(t) : "") + status +
      (t.problem ? '<p class="tr-warn" role="alert">' + esc(t.problem) + "</p>" : "") +
      (detail.msg ? '<p class="vb-err" role="alert">' + esc(detail.msg) + "</p>" : "") +
      (handing ? act : "") +
      (t.note ? '<p class="tr-quote"><span>' + (t.noteByYou ? "Your note" : esc(t.friend.name) + "\u2019s note") + "</span>\u201c" + esc(t.note) + "\u201d</p>" : "") +
      '<section class="tr-totals"><div><span>You give</span><b>' + money(t.giveCents) + '</b></div>' + bar(t.giveCents, t.getCents, f) + '' +
      '<div><span>You get</span><b>' + money(t.getCents) + '</b></div><p><b class="tr-fair ' + f.cls + '">' + esc(f.label) + "</b> " + esc(f.text) + "</p></section>" +
      '<div class="tr-lines"><section class="tr-box"><h2>You give ' + esc(t.friend.name) + "<span>" + money(t.giveCents) + "</span></h2>" + (t.youGive.length ? t.youGive.map(function (l, i) { return lineHTML(l, i, "give"); }).join("") : '<p class="muted">Nothing</p>') + "</section>" +
      '<section class="tr-box"><h2>' + esc(t.friend.name) + " gives you<span>" + money(t.getCents) + "</span></h2>" + (t.youGet.length ? t.youGet.map(function (l, i) { return lineHTML(l, i, "get"); }).join("") : '<p class="muted">Nothing</p>') + "</section></div>" +
      (handing ? "" : act) + '<p class="caption-line">Prices from ' + esc(ago(t.createdAt)) + ", when this was offered: TCGplayer market at each card\u2019s condition. Each card keeps its condition and grade when it moves.</p>";
  }
  function act(action) {
    var t = detail.data; if (!t || detail.busy) return;
    if (action === "decline" && !confirm("Decline " + t.friend.name + "\u2019s offer?")) return;
    if (action === "cancel" && !confirm(t.status === "accepted" ? "Cancel this trade? Nothing moves." : "Cancel your offer?")) return;
    if (action === "handed-over" && t.handed.them && !confirm("Move the cards now? Your cards go to " + t.friend.name + " and theirs come to you.")) return;
    detail.busy = true; detail.msg = ""; renderDetail();
    api("POST", "/api/trades/" + t.id + "/" + action, {}).then(function (fresh) {
      detail.data = fresh; detail.busy = false; renderDetail();
      if (S.list) S.list = S.list.map(function (x) { return x.id === fresh.id ? fresh : x; });   // so the next check doesn't announce it again
      if (fresh.status === "completed") { toast("Trade complete. Your binder is updating.", null); refreshBinder(); }
      loadList(true);
    }).catch(function (e) {
      detail.busy = false; detail.msg = cap(e.message); renderDetail();
      api("GET", "/api/trades/" + t.id).then(function (fresh) { if (detail.id === fresh.id) { detail.data = fresh; renderDetail(); } }).catch(function () {});
    });
  }

  // ---- the builder: your cards next to a friend's shared cards, each a list ----
  // Each side filters by set (a picker like Add cards': the sets on that side, newest first, with how much of each you own)
  // and by name, and sorts by price, set and number, or name. The friend's side also picks which shared binder to list.
  var SEARCH_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/></svg>';
  function mineItem(e) {
    var s = VB.setsByKey[e.console];
    return { key: e.key, name: e.name, setName: s ? s.name : String(e.console || "").replace(/^Pokemon /, ""), number: e.number, variant: e.variant,
      rarity: (e.match && e.match.rarity) || "", grade: e.grade, graded: e.graded, wear: e.graded ? "" : (e.price && e.price.cond) || "NM",
      images: e.images || [], unitCents: e.unitCents || 0, qty: e.qty || 1, cardId: (e.match && e.match.id) || "", setId: (e.match && e.match.set) || "" };
  }
  function theirItem(c) {
    return { key: c.key, name: c.name, setName: c.setName, number: c.number, variant: c.variant, rarity: c.rarity, grade: c.grade, graded: c.graded,
      wear: c.graded ? "" : (c.price && c.price.cond) || "NM", images: c.images || [], unitCents: c.unitCents || 0, qty: c.qty || 1, cardId: c.cardId || "", setId: c.setId || "" };
  }
  function lineItem(l, qty) { return Object.assign({}, l, { qty: Math.max(qty || 1, l.count || 1) }); }
  var byNum = function (a, b) { var x = VB.numKey(a.number), y = VB.numKey(b.number); return x[0] < y[0] ? -1 : x[0] > y[0] ? 1 : x[1] - y[1]; };
  function dexIndex() { var o = {}; (D.dexSets || []).forEach(function (s, i) { o[s.id] = { i: i, s: s }; }); return o; }   // newest first
  function newBuilder(friend, counterOf) {
    return { friend: friend, counterOf: counterOf, give: {}, get: {}, note: "", busy: false, msg: "", phone: "theirs", pop: null, popQ: "",
      known: { mine: {}, theirs: {} },
      sides: { mine: { set: "", q: "", sort: "price_desc" }, theirs: { binders: null, binder: null, data: null, set: "", q: "", sort: "price_desc", err: "", loading: false } } };
  }
  function startBuilder(oid, counterOf, done) {
    B = newBuilder({ ownerId: oid, name: "your friend" }, counterOf);
    renderBuilder();
    Promise.all([api("GET", "/api/trades/people"), api("GET", "/api/friends/binders")]).then(function (r) {
      if (!B || B.friend.ownerId !== oid) return;
      var p = (r[0].people || []).filter(function (x) { return x.ownerId === oid; })[0];
      if (!p) { B.msg = "That person isn\u2019t on the site any more."; renderBuilder(); return; }
      B.friend.name = p.name;
      var th = B.sides.theirs;
      th.binders = (r[1].binders || []).filter(function (b) { return b.ownerId === oid && !b.isWishlist; });
      th.binder = th.binders[0] ? th.binders[0].id : null;   // All cards first, when they share it
      if (done) done();
      renderBuilder();
      if (th.binder) loadTheirs();
    }).catch(function (e) { if (B) { B.msg = cap(e.message); renderBuilder(); } });
  }
  function startCounter(id) {
    var go = function (t) {
      if (t.status !== "offered") { VB.go("trades", t.id); return; }
      startBuilder(t.friend.ownerId, t.id, function () {
        B.note = "";
        t.youGive.forEach(function (l) { var i = VB.byEntryKey[l.key]; B.give[l.key] = l.count; B.known.mine[l.key] = lineItem(l, i != null ? D.entries[i].qty : l.count); });
        t.youGet.forEach(function (l) { B.get[l.key] = l.count; B.known.theirs[l.key] = lineItem(l, l.count); });
      });
    };
    var known = (S.list || []).filter(function (t) { return t.id === id; })[0];
    if (known) go(known); else api("GET", "/api/trades/" + id).then(go, function () { VB.go("trades", null); });
  }
  function loadTheirs() {
    var th = B.sides.theirs, oid = B.friend.ownerId, bid = th.binder;
    th.loading = true; th.err = ""; th.data = null; renderBuilder();
    api("GET", "/api/trades/binders/" + encodeURIComponent(oid) + "/" + encodeURIComponent(bid)).then(function (d) {
      if (!B || B.friend.ownerId !== oid || th.binder !== bid) return;
      th.data = d; th.loading = false;
      sideItems("theirs").forEach(function (it) { var k = B.known.theirs[it.key]; if (k) k.qty = it.qty; });
      renderBuilder();
    }).catch(function (e) { if (B && th.binder === bid) { th.loading = false; th.err = cap(e.message); renderBuilder(); } });
  }
  // Every card on a side (once each), before the set and search filters.
  function sideItems(side) {
    var items = [];
    if (side === "mine") items = D.entries.map(mineItem);
    else {
      var data = B.sides.theirs.data, seen = {};
      ((data && data.binder.pages) || []).forEach(function (pg) {
        pg.forEach(function (sl) { if (sl && sl.card) { var it = theirItem(Object.assign({ key: sl.card.key || sl.k }, sl.card)); if (!seen[it.key]) { seen[it.key] = 1; items.push(it); } } });
      });
    }
    items.forEach(function (it) { if (!B.known[side][it.key]) B.known[side][it.key] = it; });
    return items;
  }
  var hay = function (it) { return [it.name, it.setName, "#" + it.number, it.number, it.rarity, it.variant].join(" ").toLowerCase(); };
  function shownItems(side) {
    var sd = B.sides[side], q = sd.q.trim().toLowerCase();
    return sideItems(side).filter(function (it) { return (!sd.set || it.setId === sd.set) && (!q || hay(it).indexOf(q) >= 0); });
  }
  var SORTS = [["price_desc", "Price: high to low"], ["price_asc", "Price: low to high"], ["number", "Set and number"], ["name", "Name"]];
  function sorted(items, how) {
    var dex = dexIndex(), at = function (it) { return dex[it.setId] ? dex[it.setId].i : 1e6; }, out = items.slice();
    out.sort(how === "price_asc" ? function (a, b) { return a.unitCents - b.unitCents || byNum(a, b); }
      : how === "number" ? function (a, b) { return at(a) - at(b) || a.setName.localeCompare(b.setName) || byNum(a, b); }
      : how === "name" ? function (a, b) { return a.name.localeCompare(b.name) || b.unitCents - a.unitCents; }
      : function (a, b) { return b.unitCents - a.unitCents || byNum(a, b); });
    return out;
  }
  // The sets on a side, newest first, each with how much of it you own (as Add cards' picker shows it).
  function setOptions(side) {
    var by = {}, names = {}, dex = dexIndex(), owned = D.ownedDex || {};
    sideItems(side).forEach(function (it) { if (it.setId) { by[it.setId] = (by[it.setId] || 0) + 1; names[it.setId] = it.setName; } });
    return Object.keys(by).map(function (id) {
      var d = dex[id], tot = d ? (d.s.official || d.s.total || 0) : 0;
      return { id: id, name: d ? d.s.name : names[id], n: by[id], have: Object.keys(owned[id] || {}).length, total: tot, order: d ? d.i : 1e6 };
    }).sort(function (a, b) { return a.order - b.order || a.name.localeCompare(b.name); });
  }
  function setPicker(side) {
    var sd = B.sides[side], opts = setOptions(side), cur = opts.filter(function (o) { return o.id === sd.set; })[0];
    var html = '<div class="ac-setwrap tr-setwrap"><button type="button" class="ac-pill" data-tset="' + side + '" aria-haspopup="dialog" aria-expanded="' + (B.pop === side) + '">' +
      '<span>Set</span><b>' + esc(cur ? cur.name : "Any set") + '</b><span aria-hidden="true">\u25be</span></button>';
    if (B.pop === side) {
      var f = B.popQ.trim().toLowerCase(), list = opts.filter(function (o) { return !f || (o.name + " " + o.id).toLowerCase().indexOf(f) >= 0; });
      html += '<div class="ac-pop" role="dialog" aria-label="Choose a set"><label class="ac-pop-q">' + SEARCH_SVG +
        '<input id="trSetQ" type="search" placeholder="Find a set" aria-label="Find a set" autocomplete="off" value="' + esc(B.popQ) + '"></label>' +
        '<div class="ac-pop-list" role="listbox" aria-label="Sets">' +
        (f ? "" : '<button type="button" role="option" data-tsetpick="' + side + '" data-id="" aria-selected="' + !sd.set + '"><span class="n">Any set</span><span class="m">' + plural(sideItems(side).length, "card") + "</span></button>") +
        (list.length ? '<div class="ac-pop-h">' + (side === "mine" ? "Your sets" : esc(B.friend.name) + "\u2019s sets") + " \u00b7 newest first</div>" + list.map(function (o) {
          return '<button type="button" role="option" data-tsetpick="' + side + '" data-id="' + esc(o.id) + '" aria-selected="' + (sd.set === o.id) + '"><span class="n">' + esc(o.name) + "</span>" +
            '<span class="m">' + (side === "theirs" ? esc(B.friend.name) + " has " + o.n + " \u00b7 " : "") + "you own " + o.have + (o.total ? " of " + o.total : "") + "</span>" +
            '<span class="bar" aria-hidden="true"><i style="width:' + (o.total ? Math.min(100, Math.round(100 * o.have / o.total)) : 0) + '%"></i></span></button>';
        }).join("") : '<p class="ac-pop-none">No set matches \u201c' + esc(B.popQ) + "\u201d.</p>") + "</div></div>";
    }
    return html + "</div>";
  }
  function tile(side, it) {
    var on = !!B[side === "mine" ? "give" : "get"][it.key], wish = side === "theirs" && VB.wishlist && it.cardId && VB.wishlist.has(it.cardId);
    var label = it.name + ", " + it.setName + " #" + it.number + ", " + wearText(it) + ", " + money(it.unitCents) + (wish ? ", on your Wishlist" : "") + (on ? ", in the trade" : "");
    return '<div class="tr-tile' + (on ? " sel" : "") + '"><button type="button" class="tr-tbtn" data-pick="' + side + '" data-key="' + esc(it.key) + '" aria-pressed="' + on + '" aria-label="' + esc(label) + '">' +
      '<span class="tr-timg' + VB.pcCls(it.images) + '">' + img(it) + '<span class="vprice">' + money(it.unitCents) + "</span>" + (it.qty > 1 ? '<span class="vqty">\u00d7' + it.qty + "</span>" : "") +
      (wish ? '<span class="tr-heart" title="On your Wishlist">' + VB.wishlist.heartSvg(true) + "</span>" : "") + (on ? '<span class="tr-in">In trade</span>' : "") + "</span>" +
      '<b class="tr-tn">' + esc(it.name) + '</b><span class="tr-ts">' + esc(it.setName) + " #" + esc(it.number) + " \u00b7 " + esc(it.graded ? it.grade : it.wear) + "</span></button>" +
      VB.inspectBtn('data-tinsp="' + side + '" data-key="' + esc(it.key) + '"', it.name) + "</div>";
  }
  function panel(side) {
    var sd = B.sides[side], mine = side === "mine", title = mine ? "Your cards" : B.friend.name + "\u2019s cards", body = "";
    var binders = mine ? [] : (sd.binders || []);
    var select = binders.length > 1 ? '<label class="selpill"><span>Binder</span><select data-binder="' + side + '">' + binders.map(function (b) {
      return '<option value="' + esc(b.id) + '"' + (b.id === sd.binder ? " selected" : "") + ">" + esc(b.name + " (" + b.cardCount + ")") + "</option>";
    }).join("") + "</select></label>" : binders.length === 1 ? '<span class="muted">From ' + esc(binders[0].name) + "</span>" : "";
    if (!mine && !sd.binders) body = '<p class="muted">Loading ' + esc(B.friend.name) + "\u2019s cards\u2026</p>";
    else if (!mine && !sd.binders.length) body = '<div class="tr-empty"><b>' + esc(B.friend.name) + ' hasn\u2019t shared any binders yet.</b><span>You can still offer cards from your side; ask them to share a binder (or All cards) so you can pick theirs.</span></div>';
    else if (!mine && sd.loading) body = '<p class="muted">Loading cards\u2026</p>';
    else if (!mine && sd.err) body = '<p class="vb-err" role="alert">' + esc(sd.err) + "</p>";
    else {
      var items = shownItems(side);
      body = items.length ? '<div class="tr-grid">' + sorted(items, sd.sort).map(function (it) { return tile(side, it); }).join("") + "</div>"
        : '<p class="empty-msg">' + (sd.q ? "No cards match \u201c" + esc(sd.q) + "\u201d" + (sd.set ? " in this set" : "") + "." : sd.set ? "No cards in this set." : "No cards here yet.") + "</p>";
    }
    return '<section class="tr-panel" data-side="' + side + '" aria-label="' + esc(title) + '"><div class="tr-ph"><h2>' + esc(title) + "</h2>" + select + "</div>" +
      '<div class="tr-tools">' + setPicker(side) + VB.searchPill("trQ-" + side, mine ? "Find one of your cards" : "Find one of " + B.friend.name + "\u2019s cards", sd.q) +
      '<label class="selpill"><span>Sort</span><select data-sort="' + side + '">' + SORTS.map(function (o) { return '<option value="' + o[0] + '"' + (o[0] === sd.sort ? " selected" : "") + ">" + o[1] + "</option>"; }).join("") + "</select></label>" +
      "</div>" + body + "</section>";
  }
  function trayLines(side) {
    var picked = B[side === "mine" ? "give" : "get"];
    return Object.keys(picked).map(function (k) { var it = B.known[side][k]; return it ? Object.assign({}, it, { count: picked[k] }) : null; }).filter(Boolean);
  }
  function tray(side, lines, label, hint) {
    var c = lines.reduce(function (a, l) { return a + lineCents(l); }, 0);
    return '<section class="tr-tray" aria-label="' + esc(label) + '"><div class="tr-trh"><h2>' + esc(label) + "</h2><b>" + money(c) + "</b>" +
      '<span class="muted">' + plural(lines.reduce(function (a, l) { return a + l.count; }, 0), "card") + "</span></div>" +
      (lines.length ? '<div class="tr-tcards">' + lines.map(function (l) {
        return '<div class="tr-tc"><span class="tr-tci vslot own' + VB.pcCls(l.images) + '">' + img(l) + VB.inspectBtn('data-tinsp="' + side + '" data-key="' + esc(l.key) + '"', l.name, true) + '</span><b>' + esc(l.name) + "</b><span>#" + esc(l.number) + " \u00b7 " + money(l.unitCents) + "</span>" +
          (l.qty > 1 ? '<span class="tr-step"><button type="button" data-cnt="' + side + '" data-key="' + esc(l.key) + '" data-d="-1" aria-label="One fewer ' + esc(l.name) + '"' + (l.count > 1 ? "" : " disabled") + ">\u2212</button><b>" + l.count + "</b>" +
            '<button type="button" data-cnt="' + side + '" data-key="' + esc(l.key) + '" data-d="1" aria-label="One more ' + esc(l.name) + '"' + (l.count < l.qty ? "" : " disabled") + ">+</button></span>" : "") +
          '<button type="button" class="tr-x" data-pick="' + side + '" data-key="' + esc(l.key) + '" aria-label="Take ' + esc(l.name) + ' out">\u00d7</button></div>';
      }).join("") + "</div>" : '<p class="muted">' + esc(hint) + "</p>") + "</section>";
  }
  function renderBuilder() {
    if (!B) return;
    var give = trayLines("mine"), get = trayLines("theirs"), g = give.reduce(function (a, l) { return a + lineCents(l); }, 0), r = get.reduce(function (a, l) { return a + lineCents(l); }, 0);
    var f = fair(g, r, B.friend.name), empty = !give.length && !get.length, n = function (l) { return l.reduce(function (a, x) { return a + x.count; }, 0); };
    var send = B.counterOf ? "Send changed offer" : "Send offer";
    var a = document.activeElement, focus = a && view.contains(a) ? a.id : null, caret = focus && a.selectionStart;
    var scrollY = window.scrollY, popScroll = (view.querySelector(".tr-setwrap .ac-pop-list") || {}).scrollTop || 0;
    view.innerHTML = '<nav class="crumb"><a href="#trades" data-go="trades">Trades</a><span>/</span><b>' + (B.counterOf ? "Change offer" : "New trade") + "</b></nav>" +
      '<div class="phead"><div><h1 class="title">Trade with ' + esc(B.friend.name) + '</h1><p class="subl">' + (B.counterOf ? "Change the cards on either side and send it back. " : "") +
      "Pick from your cards and " + esc(B.friend.name) + "\u2019s shared cards. Nothing moves until you both mark your side handed over.</p></div></div>" +
      (B.msg ? '<p class="vb-err" role="alert">' + esc(B.msg) + "</p>" : "") +
      '<div class="tr-top">' + tray("mine", give, "You give", "Pick from your cards below.") +
      '<section class="tr-sum" id="trSum" aria-label="Trade summary"><div><span>You give</span><b>' + money(g) + "</b></div><div><span>You get</span><b>" + money(r) + "</b></div>" +
      bar(g, r, f) +
      '<p class="tr-verdict ' + f.cls + '"><b>' + esc(f.label) + "</b><span>" + esc(f.text || "Prices show the gap as you go.") + "</span></p>" +
      '<label class="tr-notel">Note to ' + esc(B.friend.name) + ' (optional)<input id="trNote" maxlength="300" placeholder="e.g. Can meet Saturday at the shop" value="' + esc(B.note) + '"></label>' +
      '<button type="button" class="tr-send" data-send' + (empty || B.busy ? " disabled" : "") + ">" + esc(B.busy ? "Sending\u2026" : send) + "</button>" +
      '<p class="tr-fine">Prices: TCGplayer market at each card\u2019s condition. Within 5% either way counts as even.</p></section>' +
      tray("theirs", get, "You get", "Pick from " + B.friend.name + "\u2019s cards below.") + "</div>" +
      '<div class="tr-viewbar"><p class="muted">Click a card to add it to the trade, again to take it out. The magnifier shows it up close.</p>' +
      '<div class="tr-who-seg seg" role="group" aria-label="Whose cards"><button type="button" data-tphone="mine" class="' + (B.phone === "mine" ? "on" : "") + '" aria-pressed="' + (B.phone === "mine") + '">Your cards</button>' +
      '<button type="button" data-tphone="theirs" class="' + (B.phone === "theirs" ? "on" : "") + '" aria-pressed="' + (B.phone === "theirs") + '">' + esc(B.friend.name) + "\u2019s</button></div></div>" +
      '<div class="tr-sides" data-phone="' + B.phone + '">' + panel("mine") + panel("theirs") + "</div>" +
      '<div class="tr-dock" id="trDock"><span><b>' + n(give) + " for " + n(get) + '</b> \u00b7 <span class="tr-fair ' + f.cls + '">' + esc(f.label) + "</span><br>" + money(g) + " \u2194 " + money(r) + "</span>" +
      '<button type="button" class="tr-send" data-send' + (empty || B.busy ? " disabled" : "") + ">" + esc(B.busy ? "Sending\u2026" : B.counterOf ? "Send back" : "Send offer") + "</button></div>";
    if (focus && $id(focus)) { var el = $id(focus); el.focus({ preventScroll: true }); try { if (caret != null) el.setSelectionRange(caret, caret); } catch (e) {} }
    var pl = view.querySelector(".tr-setwrap .ac-pop-list"); if (pl) pl.scrollTop = popScroll;
    if (Math.abs(window.scrollY - scrollY) > 2) window.scrollTo(0, scrollY);
    watchDock();
  }
  var $id = function (id) { return document.getElementById(id); };
  var dockObs = null;
  function watchDock() {   // the dock shows the totals and Send while the summary card is scrolled out of view
    var sum = $id("trSum"), dock = $id("trDock");
    if (dockObs) dockObs.disconnect();
    if (!sum || !dock || !window.IntersectionObserver) return;
    dockObs = new IntersectionObserver(function (es) { dock.classList.toggle("show", es[0].intersectionRatio < 0.5); }, { threshold: [0, 0.5, 1] });
    dockObs.observe(sum);
  }
  function sendOffer() {
    if (!B || B.busy) return;
    var lines = function (o) { return Object.keys(o).map(function (k) { return { key: k, count: o[k] }; }); };
    B.busy = true; B.msg = ""; renderBuilder();
    api("POST", "/api/trades", { to: B.friend.ownerId, give: lines(B.give), get: lines(B.get), note: B.note, counterOf: B.counterOf || undefined }).then(function (t) {
      B = null; detail = { id: t.id, data: t, err: "", busy: false, msg: "" }; tab = "active";
      VB.go("trades", t.id);
      toast("Offer sent to " + t.friend.name + ". It\u2019s under Active.", null);
      loadList(true);
    }).catch(function (e) { if (B) { B.busy = false; B.msg = cap(e.message); renderBuilder(); window.scrollTo({ top: 0, behavior: "smooth" }); } });
  }

  // ---- events ----
  view.addEventListener("click", function (ev) {
    var b;
    if ((b = ev.target.closest("[data-tact]"))) { act(b.getAttribute("data-tact")); return; }
    if ((b = ev.target.closest("[data-ttab]"))) { tab = b.getAttribute("data-ttab"); renderList(); var nb = $id("trTab-" + tab); if (nb) nb.focus(); return; }
    if ((b = ev.target.closest("[data-linsp]")) && detail.data) {   // a card on a trade's page
      var lp = b.getAttribute("data-linsp").split(":"), t = detail.data, line = (lp[0] === "give" ? t.youGive : t.youGet)[+lp[1]];
      if (line) inspectItem(line, lp[0] === "give" ? "You" : t.friend.name, line.count);
      return;
    }
    if (!B) return;
    if ((b = ev.target.closest("[data-tinsp]"))) {
      var is = b.getAttribute("data-tinsp"), ik = b.getAttribute("data-key"), item = B.known[is][ik];
      if (item) inspectItem(item, is === "mine" ? "You" : B.friend.name, B[is === "mine" ? "give" : "get"][ik] || 0);
      return;
    }
    if ((b = ev.target.closest("[data-tset]"))) { var ps = b.getAttribute("data-tset"); B.pop = B.pop === ps ? null : ps; B.popQ = ""; renderBuilder(); if (B.pop && $id("trSetQ")) $id("trSetQ").focus(); return; }
    if ((b = ev.target.closest("[data-tsetpick]"))) {
      var sp = b.getAttribute("data-tsetpick"); B.sides[sp].set = b.getAttribute("data-id"); B.pop = null; renderBuilder();
      var pill = view.querySelector('[data-tset="' + sp + '"]'); if (pill) pill.focus({ preventScroll: true });
      return;
    }
    if (B.pop && !ev.target.closest(".tr-setwrap")) { B.pop = null; renderBuilder(); }   // a click elsewhere closes the set picker
    if ((b = ev.target.closest("[data-pick]"))) {
      var side = b.getAttribute("data-pick"), key = b.getAttribute("data-key"), o = B[side === "mine" ? "give" : "get"];
      if (o[key]) delete o[key]; else o[key] = 1;
      renderBuilder(); return;
    }
    if ((b = ev.target.closest("[data-cnt]"))) {
      var s2 = b.getAttribute("data-cnt"), k2 = b.getAttribute("data-key"), o2 = B[s2 === "mine" ? "give" : "get"], it = B.known[s2][k2];
      if (o2[k2] && it) o2[k2] = Math.max(1, Math.min(it.qty || 1, o2[k2] + +b.getAttribute("data-d")));
      renderBuilder(); return;
    }
    // (not data-phone: app.js puts data-view on <html>, and closest() on a plain data-* name can find the page itself)
    if ((b = ev.target.closest("button[data-tphone]"))) { B.phone = b.getAttribute("data-tphone"); renderBuilder(); return; }
    if (ev.target.closest("[data-send]")) { sendOffer(); return; }
  });
  view.addEventListener("keydown", function (ev) {
    if (ev.target.getAttribute && ev.target.getAttribute("role") === "tab" && (ev.key === "ArrowRight" || ev.key === "ArrowLeft")) {   // tabs: arrow keys move between them
      var i = TABS.map(function (x) { return x[0]; }).indexOf(tab); tab = TABS[(i + (ev.key === "ArrowRight" ? 1 : TABS.length - 1)) % TABS.length][0];
      renderList(); var nb = $id("trTab-" + tab); if (nb) nb.focus(); ev.preventDefault(); return;
    }
    if (!B || !B.pop) return;
    if (ev.key === "Escape") { ev.stopPropagation(); var ps = B.pop; B.pop = null; renderBuilder(); var pill = view.querySelector('[data-tset="' + ps + '"]'); if (pill) pill.focus(); return; }
    if (ev.key === "Enter" && ev.target.id === "trSetQ") { ev.preventDefault(); var first = view.querySelector(".tr-setwrap [data-tsetpick]"); if (first) first.click(); }
  });
  view.addEventListener("change", function (ev) {
    if (!B) return;
    var t = ev.target, side;
    if ((side = t.getAttribute("data-binder"))) {
      var sd = B.sides[side]; sd.binder = t.value; sd.set = ""; sd.q = "";
      loadTheirs();
    } else if ((side = t.getAttribute("data-sort"))) { B.sides[side].sort = t.value; renderBuilder(); }
  });
  view.addEventListener("input", function (ev) {
    if (!B) return;
    var t = ev.target;
    if (t.id === "trNote") { B.note = t.value; return; }
    if (t.id === "trSetQ") { B.popQ = t.value; renderBuilder(); return; }
    var m = /^trQ-(mine|theirs)$/.exec(t.id || "");
    if (m) { B.sides[m[1]].q = t.value; renderBuilder(); }
  });
  document.addEventListener("click", function (ev) {   // outside the Trades view: close an open set picker
    // (a click inside that redrew the builder leaves its target detached: not "outside")
    if (B && B.pop && document.contains(ev.target) && !view.contains(ev.target)) { B.pop = null; renderBuilder(); }
  });

  // ---- start ----
  VB.registerTab("trades", "tradesView", show, "trades");
  VB.onData(function () { if (onTrades() && B) renderBuilder(); });   // new page data: your side's cards and prices
  window.VB_TRADES = { poll: poll };
  poll();
})();
