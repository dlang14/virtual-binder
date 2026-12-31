// Hosted site: sign in with Cognito (email + password, first-login password change), then load this user's page data
// and the app scripts. Adds Trades (trades.js), Friends and Account tabs (upload a PriceCharting CSV, refresh prices, sign out) and, for admins, an
// Admin tab (revoke or restore a user's access). Same-origin /api/ requests get the access token, so add.js works as is.
// Tokens: access and ID tokens in memory only; the refresh token in localStorage so a sign-in survives a reload.
(function () {
  "use strict";
  var C = window.VB_CONFIG || {};
  var REGIONS = [{"key":"kanto","name":"Kanto","start":1,"end":151},{"key":"johto","name":"Johto","start":152,"end":251},{"key":"hoenn","name":"Hoenn","start":252,"end":386},{"key":"sinnoh","name":"Sinnoh","start":387,"end":493},{"key":"unova","name":"Unova","start":494,"end":649},{"key":"kalos","name":"Kalos","start":650,"end":721},{"key":"alola","name":"Alola","start":722,"end":809,"note":"Includes Meltan #808 and Melmetal #809"},{"key":"galar","name":"Galar","start":810,"end":905,"note":"Includes Hisui #899-905 (Wyrdeer to Enamorus)","sub":{"name":"Hisui","start":899,"end":905}},{"key":"paldea","name":"Paldea","start":906,"end":1025}];   // build.py's region list, for the empty fallback binder
  var RT_KEY = "vb.session.v1", BKEY = "virtualBinder.binders.v1", PKEY = "pokemonBinder.kantoPicks.v1";   // keys binders.js and app.js use
  var session = { access: null, exp: 0, refresh: null, email: "" }, me = null, refreshing = null;
  var realFetch = window.fetch.bind(window);
  var esc = function (s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (ch) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]; }); };
  var $ = function (id) { return document.getElementById(id); };
  window.VB_HOSTED = true;

  // ---- Cognito, called directly (no SDK) ----
  var MESSAGES = {
    NotAuthorizedException: "Wrong email or password.", UserNotFoundException: "Wrong email or password.",
    PasswordResetRequiredException: "Your password was reset. Ask the admin for a new temporary password.",
    TooManyRequestsException: "Too many attempts. Wait a minute and try again.", LimitExceededException: "Too many attempts. Wait a minute and try again.",
    TooManyFailedAttemptsException: "Too many attempts. Wait a minute and try again.",
    ExpiredCodeException: "That sign-in took too long. Start again.", CodeMismatchException: "That sign-in took too long. Start again."
  };
  function cognito(target, body) {
    return realFetch(C.cognitoEndpoint, { method: "POST", body: JSON.stringify(body),
      headers: { "Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": "AWSCognitoIdentityProviderService." + target } })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (r.ok) return j;
          var code = String(j.__type || "").split("#").pop(), msg = MESSAGES[code] || "Sign-in failed. Try again.";
          if (code === "NotAuthorizedException" && /disabled/i.test(j.message || "")) msg = "Your access has been turned off.";
          if (code === "NotAuthorizedException" && /session is expired|Invalid session/i.test(j.message || "")) msg = MESSAGES.ExpiredCodeException;
          if (code === "InvalidPasswordException" || code === "InvalidParameterException") msg = j.message || "That password isn't allowed.";
          var e = new Error(msg); e.code = code; throw e;
        });
      });
  }
  function claims(jwt) {
    try { return JSON.parse(decodeURIComponent(escape(atob(jwt.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))))); } catch (e) { return {}; }
  }
  function keep(res) {
    session.access = res.AccessToken;
    session.exp = (claims(res.AccessToken).exp || 0) * 1000;
    if (res.RefreshToken) session.refresh = res.RefreshToken;
    session.email = claims(res.IdToken).email || session.email;
    try { localStorage.setItem(RT_KEY, JSON.stringify({ rt: session.refresh, email: session.email })); } catch (e) {}
  }
  function signIn(email, password) {
    return cognito("InitiateAuth", { AuthFlow: "USER_PASSWORD_AUTH", ClientId: C.clientId, AuthParameters: { USERNAME: email, PASSWORD: password } })
      .then(function (r) {
        if (r.AuthenticationResult) { keep(r.AuthenticationResult); return null; }
        if (r.ChallengeName === "NEW_PASSWORD_REQUIRED") return r;
        throw new Error("This account needs a sign-in step the site doesn't support. Ask the admin.");
      });
  }
  function setFirstPassword(challenge, email, password) {
    var user = (challenge.ChallengeParameters || {}).USER_ID_FOR_SRP || email;
    return cognito("RespondToAuthChallenge", { ChallengeName: "NEW_PASSWORD_REQUIRED", ClientId: C.clientId, Session: challenge.Session,
      ChallengeResponses: { USERNAME: user, NEW_PASSWORD: password } }).then(function (r) {
      if (!r.AuthenticationResult) throw new Error("Couldn't finish signing in. Try again.");
      keep(r.AuthenticationResult);
    });
  }
  function renew() {
    if (!session.refresh) return Promise.reject(new Error("signed out"));
    if (!refreshing) refreshing = cognito("InitiateAuth", { AuthFlow: "REFRESH_TOKEN_AUTH", ClientId: C.clientId, AuthParameters: { REFRESH_TOKEN: session.refresh } })
      .then(function (r) { keep(r.AuthenticationResult); })
      .then(function () { refreshing = null; }, function (e) { refreshing = null; if (e.code === "NotAuthorizedException") forget(); throw e; });
    return refreshing;
  }
  function token() { return session.access && Date.now() < session.exp - 60e3 ? Promise.resolve(session.access) : renew().then(function () { return session.access; }); }
  function forget() {
    session = { access: null, exp: 0, refresh: null, email: "" };
    try { [RT_KEY, BKEY, PKEY].forEach(function (k) { localStorage.removeItem(k); }); } catch (e) {}
  }
  function signOut() {
    var rt = session.refresh;
    forget();
    (rt ? cognito("RevokeToken", { Token: rt, ClientId: C.clientId }).catch(function () {}) : Promise.resolve()).then(function () { location.replace("/"); });
  }

  // ---- API: the access token on same-origin /api/ requests; one silent renew on 401 ----
  window.fetch = function (input, init) {
    var url = typeof input === "string" ? input : (input && input.url) || "";
    if (!/^\/api\//.test(url)) return realFetch(input, init);
    var send = function (t) {
      var o = Object.assign({}, init || {}), h = new Headers(o.headers || {});
      h.set("Authorization", "Bearer " + t); o.headers = h;
      return realFetch(input, o);
    };
    return token().then(send).then(function (r) {
      return r.status !== 401 ? r : renew().then(function () { return send(session.access); });
    }).catch(function (e) {
      if (!session.refresh) showLogin("Your session ended. Sign in again.");
      throw e;
    });
  };
  function api(method, path, body) {
    return window.fetch(path, { method: method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { if (!r.ok) { var e = new Error(j.error || "request failed (" + r.status + ")"); e.status = r.status; throw e; } return j; }); });
  }

  // ---- sign-in screens ----
  function gate() {
    var g = $("vbAuth");
    if (!g) { g = document.createElement("div"); g.id = "vbAuth"; g.className = "vb-auth"; document.body.appendChild(g); }
    document.documentElement.classList.add("vb-locked");
    return g;
  }
  function busy(text) { gate().innerHTML = '<div class="vb-card"><h1>Virtual Binder</h1><p class="vb-wait" role="status">' + esc(text) + "</p></div>"; }
  function showLogin(note) {
    var g = gate();
    g.innerHTML = '<form class="vb-card" id="vbLogin" novalidate><h1>Virtual Binder</h1><p class="vb-sub">Sign in to your collection.</p>' +
      '<label>Email<input name="email" type="email" autocomplete="username" autocapitalize="none" spellcheck="false" required value="' + esc(session.email) + '"></label>' +
      '<label>Password<input name="password" type="password" autocomplete="current-password" required></label>' +
      '<p class="vb-err" role="alert">' + esc(note || "") + '</p><button type="submit">Sign in</button></form>';
    var f = $("vbLogin");
    f.elements[f.elements.email.value ? "password" : "email"].focus();
    f.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var email = f.elements.email.value.trim(), pw = f.elements.password.value, err = f.querySelector(".vb-err"), b = f.querySelector("button");
      if (!email || !pw) { err.textContent = "Enter your email and password."; return; }
      b.disabled = true; err.textContent = "";
      signIn(email, pw).then(function (challenge) {
        session.email = email;
        if (challenge) return showNewPassword(challenge, email);
        boot();
      }).catch(function (e) { err.textContent = e.message; b.disabled = false; });
    });
  }
  function showNewPassword(challenge, email) {
    var g = gate();
    g.innerHTML = '<form class="vb-card" id="vbNewPw" novalidate><h1>Choose your password</h1>' +
      '<p class="vb-sub">This is your first sign-in, so replace the temporary password from your invite email.</p>' +
      '<input type="email" name="email" autocomplete="username" value="' + esc(email) + '" hidden>' +
      '<label>New password<input name="pw" type="password" autocomplete="new-password" minlength="12" required></label>' +
      '<label>New password again<input name="pw2" type="password" autocomplete="new-password" minlength="12" required></label>' +
      '<p class="vb-hint">At least 12 characters, with upper and lower case letters and a number.</p>' +
      '<p class="vb-err" role="alert"></p><button type="submit">Save and sign in</button></form>';
    var f = $("vbNewPw");
    f.elements.pw.focus();
    f.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var pw = f.elements.pw.value, err = f.querySelector(".vb-err"), b = f.querySelector("button");
      if (pw.length < 12) { err.textContent = "Use at least 12 characters."; return; }
      if (pw !== f.elements.pw2.value) { err.textContent = "The two passwords don't match."; return; }
      b.disabled = true; err.textContent = "";
      setFirstPassword(challenge, email, pw).then(boot).catch(function (e) {
        if (e.code === "ExpiredCodeException" || e.code === "NotAuthorizedException") return showLogin(e.message);
        err.textContent = e.message; b.disabled = false;
      });
    });
  }

  // ---- after sign-in: profile, saved binders and picks, page data, then the app ----
  // If the profile or the page data can't be loaded, the app still opens on an empty binder, so a new
  // user can upload a CSV or add cards. Signed-out or revoked users still go back to the sign-in screen.
  var UNKNOWN = { used: 0, limit: null, remaining: null, unknown: true };
  var EMPTY = { generated: "", source: "", totals: { rows: 0, cards: 0, valueCents: 0, matched: 0, unmatched: 0 },
    pricing: { rows: 0, englishRows: 0, priced: 0, fallback: 0, skipped: 0, none: 0, pcValueCents: 0, valueCents: 0, pricedValueCents: 0,
      fallbackValueCents: 0, pending: 0, unverified: 0, source: "" },
    sets: [], entries: [], dex: [], regions: REGIONS, defaultPicks: {}, defaultBinders: [], hasTypes: false, history: null, dexSets: [],
    ownedDex: {}, completion: {} };
  var degraded = "";
  function fatal(e) { return !session.refresh || e.status === 401 || e.status === 403; }
  function boot() {
    busy("Loading your binder…");
    api("GET", "/api/me").catch(function (e) {
      if (fatal(e)) throw e;
      degraded = "Some of your account details didn't load (" + e.message + "). You can still upload a CSV or add cards.";
      return { isAdmin: false, groups: [], hasCollection: null, limits: { refresh: UNKNOWN, requests: UNKNOWN } };
    }).then(function (m) {
      me = m;
      return syncSaved().catch(function (e) { if (fatal(e)) throw e; console.warn("saved binders and picks not loaded:", e.message); });
    }).then(loadView).catch(function (e) {
      if (!fatal(e)) return openEmpty(e);
      if (session.refresh) busy("Couldn't load your binder: " + e.message);
      else showLogin(/turned off/.test(e.message) ? "Your access has been turned off." : "");
    });
  }
  function openEmpty(e) {
    if (appStarted) { busy("Couldn't open the site: " + e.message + ". Reload to try again."); return; }
    console.warn("opening an empty binder:", e.message);
    if (!window.BINDER_DATA) window.BINDER_DATA = EMPTY;
    degraded = degraded || ("Your binder didn't load (" + e.message + "), so this is an empty one. Upload your PriceCharting CSV or add cards to get started.");
    return loadApp().then(function () { window.VB.showTab("account"); });
  }
  function loadView(tries) {
    tries = tries || 0;
    return api("GET", "/api/collection/view").then(function (v) {
      if (v.url) return script(v.url).then(loadApp);
      if (tries > 90) throw new Error("setting up your binder is taking too long; reload to try again");
      busy("Setting up your binder for the first time…");
      return new Promise(function (ok) { setTimeout(ok, 2000); }).then(function () { return loadView(tries + 1); });
    });
  }
  function script(src) {
    return new Promise(function (ok, fail) {
      var s = document.createElement("script");
      s.src = src; s.async = false;
      s.onload = ok; s.onerror = function () { fail(new Error("couldn't load " + src.split("?")[0])); };
      document.body.appendChild(s);
    });
  }
  var appStarted = false;
  function loadApp() {
    appStarted = true;
    window.VB_USER = claims(session.access).sub || "";   // add.js keeps each account's unsaved cards apart in this browser
    var opened = location.hash;   // app.js routes as soon as it loads, before the later scripts register their tabs
    var tabs = document.querySelector(".tabs");
    tabs.insertAdjacentHTML("beforeend", '<button data-tab="trades" role="tab">Trades</button><button data-tab="friends" role="tab">Friends</button><button data-tab="account" role="tab">Account</button>' + (me.isAdmin ? '<button data-tab="admin" role="tab">Admin</button>' : ""));
    var foot = $("foot");
    foot.insertAdjacentHTML("beforebegin", '<main id="tradesView" hidden></main><main id="friendsView" hidden></main><main id="accountView" hidden></main>' + (me.isAdmin ? '<main id="adminView" hidden></main>' : ""));
    return C.scripts.reduce(function (p, s) { return p.then(function () { return script(s); }); }, Promise.resolve()).then(function () {
      if (!window.VB) throw new Error("the page data didn't load");
      window.VB.registerTab("friends", "friendsView", friends, "friends");
      window.VB.registerTab("account", "accountView", account, "account");
      if (me.isAdmin) window.VB.registerTab("admin", "adminView", admin, "admin");
      // Every tab is registered now (trades.js registers Trades): open the address the page was opened with.
      try { history.replaceState(null, "", opened || location.pathname); } catch (err) {}
      window.dispatchEvent(new PopStateEvent("popstate"));
      var g = $("vbAuth"); if (g) g.remove();
      document.documentElement.classList.remove("vb-locked");
      watchFill();
    });
  }

  // ---- image fill after an upload: progress pill, and new images dropped into the open page ----
  var fillTimer = null, fillSeen = null;
  function watchFill() {
    if (fillTimer) return;
    fillTimer = setTimeout(function () {
      api("GET", "/api/build/status").then(function (s) {
        fillTimer = null;
        var f = s.images, pill = $("vbFill");
        if (!pill) { document.body.insertAdjacentHTML("beforeend", '<div id="vbFill" class="vb-fill" role="status" hidden></div>'); pill = $("vbFill"); }
        if (!f || (f.state !== "running" && fillSeen === null)) { pill.hidden = true; return; }   // nothing new this visit
        var stamp = s.finishedAt + ":" + f.checked;
        if (fillSeen !== null && stamp !== fillSeen) newImages();
        fillSeen = stamp;
        var of = f.need != null ? " " + f.checked + " of " + f.need + " checked · " + f.found + " found" : "";
        pill.hidden = false;
        if (f.state === "running") { pill.textContent = "Finding card images…" + of; watchFill(); return; }
        pill.textContent = f.state === "done" ? "Image search done:" + of
          : "Image search paused:" + of + ". Refresh prices looks for the rest.";
        setTimeout(function () { pill.hidden = true; }, 8000);
      }).catch(function () { fillTimer = null; setTimeout(watchFill, 30000); });
    }, fillSeen === null ? 0 : 10000);
  }
  function newImages() {   // the fill rewrote the page data: show it in the open page
    window.VB.refreshData().catch(function (e) { console.warn("new images not loaded:", e.message); });
  }
  // How the app (VB.refreshData in app.js) gets rebuilt page data here: the API hands out a short presigned URL for it.
  window.VB_LOAD_DATA = function () {
    return api("GET", "/api/collection/view").then(function (v) {
      if (!v.url) throw new Error("your page data isn't ready yet");
      return window.VB.loadDataScript(v.url);
    });
  };

  // ---- My Binders and Pokédex picks: the server copy wins at sign-in; every local save is sent back (debounced) ----
  var SYNCED = {};
  SYNCED[BKEY] = { path: "/api/binders", field: "store", timer: null };
  SYNCED[PKEY] = { path: "/api/picks", field: "picks", timer: null };
  var realSet = Storage.prototype.setItem;
  function syncSaved() {
    return Promise.all(Object.keys(SYNCED).map(function (k) {
      var c = SYNCED[k];
      return api("GET", c.path).then(function (r) {
        try { if (r[c.field]) realSet.call(localStorage, k, JSON.stringify(r[c.field])); else localStorage.removeItem(k); } catch (e) {}
      });
    })).then(function () {
      Storage.prototype.setItem = function (k, v) {
        realSet.call(this, k, v);
        var c = SYNCED[k];
        if (c && this === window.localStorage) { c.pending = v; clearTimeout(c.timer); c.timer = setTimeout(function () { var t = c.pending; c.pending = null; push(c, t); }, 400); }
      };
      window.addEventListener("pagehide", function () {
        Object.keys(SYNCED).forEach(function (k) {
          var c = SYNCED[k];
          if (c.pending != null) { clearTimeout(c.timer); var t = c.pending; c.pending = null; push(c, t); }
        });
      });
    });
  }
  function push(c, text) {
    var body = {}; try { body[c.field] = JSON.parse(text); } catch (e) { return; }
    api("PUT", c.path, body).catch(function (e) { console.warn(c.path + " not saved:", e.message); });
  }


  // ---- Friends tab: live read-only view of other users' shared binders ----
  var friendState = { key: null, data: null, at: 0, req: 0, bound: false, filters: noFilters(), rows: [] };
  function friends(arg) {
    var v = $("friendsView"); if (!v) return;
    if (!friendState.bound) {
      friendState.bound = true;
      window.VB.bindPager(v, function () { return friendState.at; }, function (at) { friendState.at = at; paintFriend(); });
      v.addEventListener("input", function (ev) { if (ev.target.id === "ffQ") filterFriend("q", ev.target.value); });
      v.addEventListener("change", function (ev) { var k = ev.target.getAttribute("data-ff"); if (k) filterFriend(k, ev.target.value); });
      v.addEventListener("click", function (ev) {
        if (ev.target.closest("[data-ffclear]")) { clearFriendFilters(); return; }
        var wb = ev.target.closest("[data-fwish]");
        if (wb && friendState.data && window.VB && window.VB.wishlist) {
          var idx = +wb.getAttribute("data-fwish"), it = (friendState.data.binder.items || [])[idx];
          if (!it) return;
          var on = window.VB.wishlist.toggle(it);
          wb.classList.toggle("wish-on", on);
          wb.textContent = on ? "On wishlist ✓" : "+ Wishlist";
          return;
        }
        var wz = ev.target.closest("[data-fwzoom]");
        if (wz && friendState.data) {
          var it2 = (friendState.data.binder.items || [])[+wz.getAttribute("data-fwzoom")];
          if (it2) openFriendWishZoom(it2, friendState.data);
          return;
        }
        var pk = ev.target.closest(".vb-ro-slot.filled[data-fp]");
        if (!pk || !friendState.data) return;
        var pg = friendState.data.binder.pages[+pk.getAttribute("data-fp")];
        var slot = pg && pg[+pk.getAttribute("data-fs")];
        if (slot && slot.card) openFriendZoom(slot.card, friendState.data);
      });
    }
    if (arg && arg.indexOf(":") > 0) {
      var cut = arg.indexOf(":"), oid = arg.slice(0, cut), bid = arg.slice(cut + 1);
      var keep = friendState.key === arg && friendState.data;
      if (keep) renderFriendBinder();
      loadFriendBinder(oid, bid, arg, !!keep);
      return;
    }
    friendState.key = null; friendState.data = null; friendState.at = 0; friendState.filters = noFilters();
    loadFriendList();
  }
  function friendCovers(list) {
    var VB = window.VB;
    return '<div class="covers">' + list.map(function (b) {
      var color = VB.colorFor(b.ownerId + ":" + b.id), thumb = b.cover && b.cover[0] ? (b.cover[0].thumb || b.cover[0].img) : "";
      var total = Math.max(1, (b.pageCount || 1) * b.layout * b.layout), pct = Math.round(100 * Math.min(1, (b.cardCount || 0) / total));
      var line = b.cardCount + " card" + (b.cardCount === 1 ? "" : "s") + (b.sharePrices && b.valueCents != null ? " · " + VB.money(b.valueCents) : "");
      var target = "friends/" + b.ownerId + ":" + b.id;
      return '<a class="bcover" href="#' + esc(target) + '" data-go="' + esc(target) + '" style="--bc:' + color + '">' +
        '<span class="cv3d"><span class="cv-spine"></span>' + (thumb ? '<span class="cv-card"><img loading="lazy" src="' + esc(thumb) + '" alt=""></span>' : '<span class="cv-blank">' + esc(b.name) + "</span>") +
        '<span class="cv-tag" title="' + (b.isWishlist ? "Read-only shared wishlist" : "Read-only shared binder") + '">' + (b.isWishlist ? "Wishlist" : "Read-only") + '</span></span>' +
        '<span class="cv-name">' + esc(b.name) + '</span><span class="cv-line">' + esc(line) + '</span><span class="cv-bar"><i style="width:' + pct + '%"></i></span></a>';
    }).join("") + "</div>";
  }
  function loadFriendList() {
    var v = $("friendsView"), seq = ++friendState.req;
    var head = '<div class="phead"><div><h1 class="title">Friends\u2019 Binders</h1><p class="subl">Shared binders, read-only and always live.</p></div></div>';
    v.innerHTML = head + '<p class="muted">Loading shared binders…</p>';
    api("GET", "/api/friends/binders").then(function (out) {
      if (seq !== friendState.req) return;
      var list = (out && out.binders) || [];
      var mine = list.filter(function (b) { return b.mine; }), others = list.filter(function (b) { return !b.mine; });
      var groups = [], byOwner = {};
      others.forEach(function (b) {
        var g = byOwner[b.ownerId];
        if (!g) { g = byOwner[b.ownerId] = { ownerId: b.ownerId, ownerName: b.ownerName, ownerEmail: b.ownerEmail, binders: [] }; groups.push(g); }
        g.binders.push(b);
      });
      var n = function (k, w) { return k + " " + w + (k === 1 ? "" : "s"); };
      v.innerHTML = head +
        '<div class="sec-h"><h2>Your shared binders</h2>' + (mine.length ? '<span class="muted">' + n(mine.length, "shared binder") + "</span>" : "") + "</div>" +
        (mine.length ? friendCovers(mine) :
          '<p class="muted">You haven\u2019t shared any binders yet. Open a binder under <a href="#binders" data-go="binders">Binders</a> and click <b>Share</b>.</p>') +
        '<div class="sec-h"><h2>Friends\u2019 shared binders</h2>' + (others.length ? '<span class="muted">' + n(others.length, "shared binder") + " from " + n(groups.length, "friend") + "</span>" : "") + "</div>" +
        (others.length ? groups.map(function (g) {
          var meta = (g.ownerEmail && g.ownerEmail !== g.ownerName ? g.ownerEmail + " · " : "") + n(g.binders.length, "shared binder");
          return '<div class="sec-h sub"><h3>' + esc(g.ownerName) + '</h3><span class="muted">' + esc(meta) +
            ' \u00b7 <button type="button" class="link" data-go="trades/new:' + esc(g.ownerId) + '">Trade with ' + esc(g.ownerName) + "</button></span></div>" + friendCovers(g.binders);
        }).join("") : '<p class="muted">No friends have shared any binders yet. When one does, it appears here and stays up to date.</p>');
    }).catch(function (e) {
      if (seq !== friendState.req) return;
      v.innerHTML = '<div class="phead"><div><h1 class="title">Friends\u2019 Binders</h1></div></div><p class="vb-err" role="alert">Couldn\u2019t load shared binders: ' + esc(e.message) + "</p>";
    });
  }
  function loadFriendBinder(oid, bid, key, silent) {
    var v = $("friendsView"), seq = ++friendState.req;
    friendState.key = key;
    if (!silent) {
      friendState.data = null; friendState.at = 0; friendState.filters = noFilters();
      v.innerHTML = '<nav class="crumb"><a href="#friends" data-go="friends">Friends</a><span>/</span><b>Loading…</b></nav><p class="muted">Loading shared binder…</p>';
    }
    api("GET", "/api/friends/binders/" + encodeURIComponent(oid) + "/" + encodeURIComponent(bid)).then(function (data) {
      if (seq !== friendState.req) return;
      friendState.data = data;
      if (!silent) friendState.at = 0;
      renderFriendBinder();
    }).catch(function (e) {
      if (seq !== friendState.req) return;
      var msg = e.status === 404 ? "This binder is no longer shared or doesn\u2019t exist." : e.message;
      v.innerHTML = '<nav class="crumb"><a href="#friends" data-go="friends">Friends</a><span>/</span><b>Unavailable</b></nav>' +
        '<div class="bempty"><h2>Binder unavailable</h2><p>' + esc(msg) + '</p><p><button type="button" class="btn primary" data-go="friends">Back to Friends\u2019 Binders</button></p></div>';
    });
  }
  // ---- filters for the open shared binder: search, set, type, rarity and condition, with the controls and matching My
  // Binders' tray uses (binders.js). They only choose which of the cards already sent here are drawn: nothing is asked of
  // the server, and the friend's pages stay as they are. A menu shows only when it would leave some cards out, so what
  // wasn't shared (conditions come with the prices) or isn't known (a Wishlist has no types or rarities) has no menu.
  var FRIEND_MENUS = [["set", "Set", "All sets"], ["type", "Type", "All types"], ["rarity", "Rarity", "Any rarity"], ["cond", "Condition", "Any condition"]];
  function noFilters() { return { q: "", set: "", type: "", rarity: "", cond: "" }; }
  function friendMenusOn() { return FRIEND_MENUS.filter(function (m) { return friendState.filters[m[0]]; }); }
  function filtering() { return !!(friendState.filters.q.trim() || friendMenusOn().length); }
  // Every filled pocket in the binder's order, with where it sits (p, s); for a Wishlist, its items (i).
  function friendRows(b) {
    if (b.isWishlist) return (b.items || []).map(function (it, i) {
      return { i: i, c: { name: it.name, number: it.number, variant: it.printing, console: it.setId || it.setName, setName: it.setName || it.setId || "Unknown set" } };
    });
    var out = [];
    b.pages.forEach(function (pg, p) { pg.forEach(function (slot, s) { if (slot) out.push({ p: p, s: s, slot: slot, c: slot.card || null }); }); });
    return out;
  }
  function friendCond(c) { return c.graded ? "graded" : "price" in c ? (c.price && c.price.cond) || "" : "raw"; }
  function friendHas(c, k, v) {
    return k === "set" ? c.console === v : k === "type" ? window.VB.binders.isType(c, v) : k === "rarity" ? String(c.rarity || "").toLowerCase() === v : friendCond(c) === v;
  }
  function friendOptions(k, cards) {
    var VB = window.VB, seen = {}, by = function (x, y) { return x[1].localeCompare(y[1]); };
    if (k === "type") return VB.binders.typeFilters.map(function (t) { return [t, t]; });
    if (k === "cond") return [["raw", "Ungraded"]].concat(Object.keys(VB.WEAR).map(function (w) { return [w, VB.WEAR[w]]; }), [["graded", "Graded"]]);
    cards.forEach(function (c) { var v = k === "set" ? c.console : String(c.rarity || "").toLowerCase(); if (v && !seen[v]) seen[v] = k === "set" ? c.setName : c.rarity; });
    return Object.keys(seen).map(function (v) { return [v, seen[v]]; }).sort(by);
  }
  function friendFilterBar(b) {
    var VB = window.VB, f = friendState.filters, rows = friendState.rows = friendRows(b);
    var cards = rows.filter(function (r) { return r.c; }).map(function (r) { return r.c; });
    var menus = FRIEND_MENUS.map(function (m) {
      var k = m[0], some = false, opts = friendOptions(k, cards).filter(function (o) {
        var n = cards.filter(function (c) { return friendHas(c, k, o[0]); }).length;
        if (n && n < cards.length) some = true;
        return n;
      });
      // The binder is live: a choice the friend's last card for has gone goes back to "all" instead of hiding everything.
      if (!some || !opts.some(function (o) { return o[0] === f[k]; })) f[k] = "";
      return some ? VB.selectPill(m[1], 'id="ff-' + k + '" data-ff="' + k + '" aria-label="' + m[1] + '"', [["", m[2]]].concat(opts), f[k]) : "";
    }).join("");
    if (!cards.length) { friendState.filters = noFilters(); return ""; }
    return '<div class="vb-filters" role="search" aria-label="Filter these cards">' + VB.searchPill("ffQ", b.isWishlist ? "Find in wishlist" : "Find in binder", f.q) + menus +
      '<div class="vb-fstat"><span id="ffCount" role="status"></span><button type="button" class="btn" id="ffClear" data-ffclear hidden>Clear filters</button></div></div>';
  }
  function friendShown() {
    var VB = window.VB, f = friendState.filters, q = f.q.trim().toLowerCase(), menus = friendMenusOn();
    return friendState.rows.filter(function (r) {
      if (r.c) return (!q || VB.binders.hayOf(r.c, r.c.setName).indexOf(q) >= 0) && menus.every(function (m) { return friendHas(r.c, m[0], f[m[0]]); });
      var k = r.slot.dex && VB.DEX[r.slot.dex - 1];   // a placeholder is only a species: a search can find it, a menu can't
      return !!(k && q && !menus.length && (k.name + " #" + k.dex).toLowerCase().indexOf(q) >= 0);
    });
  }
  function friendCount(rows, b, showPrices) {
    var el = $("ffCount"), btn = $("ffClear"); if (!el) return;
    var on = filtering(), all = friendState.rows.filter(function (r) { return r.c; }).length, mine = rows.filter(function (r) { return r.c; });
    var sum = mine.reduce(function (a, r) { return a + (b.isAllCards ? r.c.valueCents || r.c.unitCents || 0 : r.c.unitCents || 0); }, 0);   // as the binder's own total counts copies (friends.py)
    var text = on ? mine.length + " of " + all + " card" + (all === 1 ? "" : "s") + " match" + (mine.length === 1 ? "es" : "") + (showPrices && mine.length ? " · " + window.VB.money(sum) : "") : "";
    if (el.textContent !== text) el.textContent = text;
    btn.hidden = !on;
  }
  function noMatchHTML(what) { return '<p class="empty-msg">Nothing in this ' + what + " matches " + (friendMenusOn().length ? "those filters" : "that search") + '. <button type="button" class="link" data-ffclear>Clear filters</button></p>'; }
  // Redraws the page, keeping the cursor in the search box or menu someone is using (a reopened binder reloads behind them).
  function redrawFriend(v, html) {
    var f = document.activeElement, id = f && v.contains(f) ? f.id : "", from = id === "ffQ" ? f.selectionStart : null, to = id === "ffQ" ? f.selectionEnd : null;
    v.innerHTML = html;
    var el = id ? $(id) : null; if (!el) return;
    el.focus({ preventScroll: true });
    if (from != null && el.setSelectionRange) el.setSelectionRange(from, to);
  }
  function filterFriend(k, value) {
    friendState.filters[k] = value; friendState.at = 0; paintFriend();
  }
  function clearFriendFilters() {
    friendState.filters = noFilters(); friendState.at = 0;
    FRIEND_MENUS.forEach(function (m) { if ($("ff-" + m[0])) $("ff-" + m[0]).value = ""; });
    if ($("ffQ")) { $("ffQ").value = ""; $("ffQ").focus({ preventScroll: true }); }
    paintFriend();
  }
  function paintFriend() {
    if (!friendState.data) return;
    if (friendState.data.binder.isWishlist) paintFriendWishlist(); else paintFriendPages();
  }
  function friendSlotHTML(slot, p, s, showPrices) {
    var VB = window.VB;
    if (!slot) return '<div class="vslot empty bslot vb-ro-slot"></div>';
    if (slot.dex) {
      var k = VB.DEX[slot.dex - 1];
      if (!k) return '<div class="vslot empty bslot vb-ro-slot"></div>';
      return '<div class="vslot miss dex bslot ph vb-ro-slot" title="' + esc(k.name + " · placeholder") + '">' +
        '<img class="sil" src="' + esc(k.art) + '" alt=""><span class="mno">' + VB.pad3(k.dex) + '</span><span class="mnm">' + esc(k.name) + "</span></div>";
    }
    if (slot.gone || !slot.card) {
      return '<div class="vslot miss bslot gone vb-ro-slot"><span class="mnm"><b>No longer in collection</b></span></div>';
    }
    var c = slot.card, art = c.species && c.species[0] && VB.DEX[c.species[0] - 1] ? VB.DEX[c.species[0] - 1].art : null;
    return '<div class="vslot own bslot filled vb-ro-slot' + VB.pcCls(c.images) + '" data-fp="' + p + '" data-fs="' + s + '" title="' + esc(c.product + " · " + c.setName + " #" + c.number + " · click for details") + '">' +
      VB.imgTag(c.images, { alt: c.name, art: c.images && c.images.length ? art : null, fbHtml: VB.placeholder(c.name, c.console, c.number) }) +
      (showPrices && c.unitCents != null ? '<span class="vprice">' + VB.money(c.unitCents) + "</span>" : "") + (c.qty > 1 ? '<span class="vqty">×' + c.qty + "</span>" : "") + "</div>";
  }
  var friendFx = { rate: 1.08, fallback: true }, friendWishSeq = 0;
  // A shared Wishlist with prices carries the owner's nightly prices (friends.py); a card they don't cover is looked up live.
  function friendNightly(it) {
    var b = friendState.data && friendState.data.binder, W = window.VB.wishlist;
    return b && b.prices && W && W.priceKey ? b.prices[W.priceKey(it)] || null : null;
  }
  function friendRec(it) {
    var n = friendNightly(it), W = window.VB.wishlist, live = W ? W.cachedPrice(it.id) : null;
    return n ? { price: n, pid: n.pid || (live && live.pid) || "", image: (live && live.image) || "", nightly: true } : live;
  }
  function friendWishCardHTML(it, idx, showPrices) {
    var VB = window.VB, W = VB.wishlist;
    var rec = showPrices && W ? friendRec(it) : null;
    var fmt = showPrices && W && rec && rec.price ? W.formatUsdPrice(rec.price, friendFx) : null;
    var pid = it.tcgplayerId || (rec && rec.pid) || "";
    var buyUrl = W ? W.tcgplayerUrl(it, pid) : "https://www.tcgplayer.com/search/pokemon/product?q=" + encodeURIComponent(it.name);
    var src = it.image || (rec && rec.image) || "";
    var img = src ? '<img loading="lazy" decoding="async" referrerpolicy="no-referrer" src="' + esc(src) + '" alt="' + esc(it.name) + '">' : '<div class="noimg">' + VB.placeholder(it.name, it.setName, it.number) + "</div>";
    var on = W && W.has(it.id);
    var pHtml = !showPrices ? ""
      : !rec ? '<div class="cp none">Loading price…</div>'
      : fmt ? '<div class="cp" title="' + esc(fmt.title) + '">' + esc(fmt.text) + ' <span class="src">' + esc(fmt.source) + "</span></div>"
      : '<div class="cp none">—</div>';
    return '<div class="ccard wcard">' +
      '<div class="cimg" data-fwzoom="' + idx + '" title="Click for details">' + img + "</div>" +
      '<div class="cn" title="' + esc(it.name) + '">' + esc(it.name) + "</div>" +
      '<div class="cs">' + esc(it.setName || it.setId || "Unknown set") + (it.number ? " · #" + esc(it.number) : "") +
      (it.printing ? ' · <span class="wpr">' + esc(it.printing) + "</span>" : "") + "</div>" +
      pHtml +
      '<div class="cl wact"><a href="' + esc(buyUrl) + '" target="_blank" rel="noopener noreferrer">TCGplayer ↗</a>' +
      (W ? '<button type="button" class="link' + (on ? " wish-on" : "") + '" data-fwish="' + idx + '">' + (on ? "On wishlist ✓" : "+ Wishlist") + "</button>" : "") +
      "</div></div>";
  }
  function friendWishSub(items, showPrices, who, mine) {
    var VB = window.VB, W = VB.wishlist;
    var base = "Shared by " + (mine ? "you" : who) + " · " + items.length + " card" + (items.length === 1 ? "" : "s");
    if (!showPrices || !items.length || !W) return base;
    var sum = 0, priced = 0, loading = 0;
    items.forEach(function (it) {
      var rec = friendRec(it);
      if (!rec) { loading++; return; }
      var fmt = rec.price ? W.formatUsdPrice(rec.price, friendFx) : null;
      if (fmt) { sum += fmt.usdCents; priced++; }
    });
    if (loading) return base + " · Loading prices…";
    if (priced) return base + " · Est. " + VB.money(sum) + " USD (" + (items.some(friendNightly) ? "nightly prices, Near Mint" : "TCGdex market") + ")";
    return base;
  }
  function renderFriendWishlist(v, data) {
    var VB = window.VB, W = VB.wishlist, b = data.binder, items = b.items || [];
    var showPrices = !!b.sharePrices, color = "#C2185B", bar = friendFilterBar(b);
    var thumb = b.cover && b.cover[0] ? (b.cover[0].thumb || b.cover[0].img) : "";
    var who = data.ownerEmail && data.ownerEmail !== data.ownerName ? data.ownerName + " (" + data.ownerEmail + ")" : data.ownerName;
    redrawFriend(v, '<nav class="crumb"><a href="#friends" data-go="friends">Friends</a><span>/</span><span>' + (data.mine ? "Your shared binders" : esc(data.ownerName)) + "</span><span>/</span><b>Wishlist</b></nav>" +
      '<div class="bhead"><div class="bh-l"><span class="bthumb wthumb" style="--bc:' + color + '">' +
      (thumb ? '<img src="' + esc(thumb) + '" alt="">' : (W ? '<span class="wthumb-ic">' + W.heartSvg(true) + "</span>" : "")) + "</span>" +
      '<div><h1 class="title">Wishlist <span class="vb-ro-badge">Read-only</span></h1><p class="subl" id="fwishSub">' + esc(friendWishSub(items, showPrices, who, data.mine)) + "</p></div></div>" +
      '<div class="bh-r"><button type="button" class="btn" data-go="friends">All shared binders</button></div></div>' + bar +
      (items.length ? '<div id="ffBody"></div>'
        : '<div class="bempty"><h2>Wishlist is empty</h2><p>' + (data.mine ? "Your" : esc(data.ownerName) + "’s") + " wishlist has no cards yet.</p></div>"));
    paintFriendWishlist();
    var repaint = function () { var s = $("fwishSub"); if (s) s.textContent = friendWishSub(items, showPrices, who, data.mine); paintFriendWishlist(); };
    if (showPrices && items.length && W) {
      var seq = ++friendWishSeq;
      W.getEurUsdRate().then(function (fx) {
        if (seq !== friendWishSeq) return;
        friendFx = fx;
        var need = items.filter(function (it) {   // a nightly price still needs a picture when the item has none
          return (!friendNightly(it) || !it.image) && (W.needsFetch ? W.needsFetch(it.id) : !W.cachedPrice(it.id));
        });
        if (!need.length) { repaint(); return; }
        var i = 0, workers = [];
        for (var k = 0; k < Math.min(6, need.length); k++) {
          workers.push((function next() {
            if (i >= need.length || seq !== friendWishSeq) return Promise.resolve();
            var it = need[i++];
            return W.fetchCardPrice(it.id).then(function () {
              if (seq !== friendWishSeq) return;
              repaint();
              return next();
            });
          })());
        }
        return Promise.all(workers);
      });
    }
  }
  function paintFriendWishlist() {
    var body = $("ffBody"), b = friendState.data && friendState.data.binder; if (!body || !b || !b.isWishlist) return;
    var rows = friendShown();
    friendCount(rows, b, false);
    body.innerHTML = rows.length ? '<div class="cgrid wgrid">' + rows.map(function (r) { return friendWishCardHTML(b.items[r.i], r.i, !!b.sharePrices); }).join("") + "</div>" : noMatchHTML("wishlist");
  }
  function openFriendWishZoom(it, data) {
    var VB = window.VB, W = VB.wishlist, showPrices = !!(data.binder && data.binder.sharePrices);
    var rec = showPrices && W ? friendRec(it) : null;
    var src = it.image || (rec && rec.image) || "";
    // The large picture from whichever source it came from (TCGdex, the Pokémon TCG API, TCGplayer), else the small one
    var big = VB.bigImg ? VB.bigImg(src) : src.replace("/low.webp", "/high.webp");
    VB.setZoomImg(src ? (big !== src ? [{ img: big, thumb: src, source: "db" }] : []).concat([{ img: src, thumb: src, source: "db" }]) : [], null);
    var fmt = showPrices && W && rec && rec.price ? W.formatUsdPrice(rec.price, friendFx) : null;
    var pid = it.tcgplayerId || (rec && rec.pid) || "";
    var buyUrl = W ? W.tcgplayerUrl(it, pid) : "https://www.tcgplayer.com/search/pokemon/product?q=" + encodeURIComponent(it.name);
    var on = W && W.has(it.id);
    $("zoomInfo").innerHTML = "<h3>" + esc(it.name) + (it.printing ? ' <span class="var">· ' + esc(it.printing) + "</span>" : "") + "</h3>" +
      "<div>" + esc(it.setName || it.setId || "Unknown set") + (it.number ? " · #" + esc(it.number) : "") + " · Wishlist (NM)</div>" +
      "<dl>" + (showPrices ? "<dt>Market price</dt><dd>" + (fmt ? esc(fmt.text) + " · " + esc(fmt.source) : "No TCGdex price available") + "</dd>" : "") +
      "<dt>Owner</dt><dd>" + (data.mine ? "You" : esc(data.ownerName)) + " (read-only)</dd></dl>" +
      '<div class="zact">' + (W ? '<button type="button" class="btn' + (on ? " wish-on" : " primary") + '" data-friend-wish="1">' + (on ? "On your wishlist ✓ (Remove)" : "+ Add to your wishlist") + "</button>" : "") +
      '<a class="btn" href="' + esc(buyUrl) + '" target="_blank" rel="noopener noreferrer">Buy on TCGplayer ↗</a></div>';
    friendZoomWish = it;
    $("zoom").hidden = false;
  }
  var friendZoomWish = null;
  $("zoomInfo").addEventListener("click", function (ev) {
    var b = ev.target.closest("[data-friend-wish]");
    if (!b || !friendZoomWish || !window.VB || !window.VB.wishlist) return;
    ev.stopPropagation();
    var on = window.VB.wishlist.toggle(friendZoomWish);
    b.classList.toggle("wish-on", on);
    b.classList.toggle("primary", !on);
    b.textContent = on ? "On your wishlist ✓ (Remove)" : "+ Add to your wishlist";
    if (friendState.data && friendState.data.binder && friendState.data.binder.isWishlist && $("friendsView") && !$("friendsView").hidden) {
      renderFriendWishlist($("friendsView"), friendState.data);
    }
  });
  function renderFriendBinder() {
    var v = $("friendsView"), data = friendState.data;
    if (!v || !data) return;
    if (data.binder && data.binder.isWishlist) { renderFriendWishlist(v, data); return; }
    var VB = window.VB, b = data.binder, color = VB.colorFor(data.ownerId + ":" + b.id);
    var showPrices = friendPrices(b), bar = friendFilterBar(b);
    var thumb = b.cover && b.cover[0] ? (b.cover[0].thumb || b.cover[0].img) : "";
    var who = data.ownerEmail && data.ownerEmail !== data.ownerName ? data.ownerName + " (" + data.ownerEmail + ")" : data.ownerName;
    redrawFriend(v, '<nav class="crumb"><a href="#friends" data-go="friends">Friends</a><span>/</span><span>' + (data.mine ? "Your shared binders" : esc(data.ownerName)) + "</span><span>/</span><b>" + esc(b.name) + "</b></nav>" +
      '<div class="bhead"><div class="bh-l"><span class="bthumb" style="--bc:' + color + '">' + (thumb ? '<img src="' + esc(thumb) + '" alt="">' : "") + "</span>" +
      '<div><h1 class="title">' + esc(b.name) + ' <span class="vb-ro-badge">Read-only</span></h1><p class="subl">Shared by ' + (data.mine ? "you" : esc(who)) + " · " +
      b.cardCount + " card" + (b.cardCount === 1 ? "" : "s") + (showPrices ? " · " + VB.money(b.valueCents) : "") + " · " + b.pages.length + " page" + (b.pages.length === 1 ? "" : "s") +
      (b.placeholderCount ? " · " + b.placeholderCount + " placeholder" + (b.placeholderCount === 1 ? "" : "s") : "") +
      (b.goneCount ? " · " + b.goneCount + " no longer owned" : "") + "</p></div></div>" +
      '<div class="bh-r">' + (data.mine ? "" : '<button type="button" class="btn primary" data-go="trades/new:' + esc(data.ownerId) + '">Trade with ' + esc(data.ownerName) + "</button>") +
      '<button type="button" class="btn" data-go="friends">All shared binders</button></div></div>' + bar + '<section class="bpages vb-friend-pages" id="ffBody"></section>');
    paintFriendPages();
  }
  function friendPrices(b) { return !!(b.sharePrices && b.valueCents != null); }
  // The pages: the binder's own when nothing is filtered (gaps and all), else the matching cards in the same order, on as
  // many pages of the same size as they need. A pocket keeps its place in the friend's binder, so a click opens the right card.
  function paintFriendPages() {
    var body = $("ffBody"), data = friendState.data; if (!body || !data || data.binder.isWishlist) return;
    var VB = window.VB, b = data.binder, n = b.layout === 4 ? 4 : 3, showPrices = friendPrices(b), on = filtering(), rows = on ? friendShown() : [];
    friendCount(rows, b, showPrices);
    if (on && !rows.length) { body.innerHTML = noMatchHTML("binder"); return; }
    var pages = on ? VB.chunkPages(rows, n * n, null) : b.pages.map(function (pg, p) { return pg.map(function (slot, s) { return { slot: slot, p: p, s: s }; }); });
    friendState.at = VB.clampAt(friendState.at, pages.length);
    var html = pages.map(function (pg, i) {   // only the open pages are drawn
      return i < friendState.at || i >= friendState.at + VB.perSpread() ? [] : pg.map(function (r) { return friendSlotHTML(r && r.slot, r && r.p, r && r.s, showPrices); });
    });
    body.innerHTML = VB.spreadHTML(html, friendState.at, VB.colorFor(data.ownerId + ":" + b.id), n) +
      '<p class="caption-line">' + (on ? "Only the matching cards, in the order they\u2019re kept in " : "Read-only view of ") + (data.mine ? "your" : esc(data.ownerName) + "\u2019s") + " binder. Click any card for details.</p>";
  }
  function openFriendZoom(c, data) {
    var VB = window.VB, art = c.species && c.species[0] && VB.DEX[c.species[0] - 1] ? VB.DEX[c.species[0] - 1].art : null;
    var showPrices = !!(data.binder && data.binder.sharePrices && c.unitCents != null);
    // Shared prices carry the condition and printing but not the source (friends.py PRICE_FIELDS), so the line is built
    // here: "$79.65 · Near Mint · Holofoil".
    var pr = c.price || {}, priceLine = VB.money(c.unitCents) + (pr.cond ? " · " + esc(VB.WEAR[pr.cond] || pr.cond) : "") +
      (pr.printing ? " · " + esc(pr.printing) : "") + (pr.state === "kept" ? " · last listed" : "");
    VB.setZoomImg(c.images, art);
    var chips = [VB.gradeChip(c), showPrices ? VB.priceChips([c]) : ""].filter(Boolean).join("");
    var W = VB.wishlist, img0 = c.images && c.images[0] ? (c.images[0].thumb || c.images[0].img) : "";
    friendZoomWish = c.cardId ? { id: c.cardId, name: c.name, setId: c.setId || "", setName: c.setName || "", number: c.number || "", image: img0, printing: c.variant || "", tcgplayerId: "" } : null;
    var onWish = W && friendZoomWish && W.has(friendZoomWish.id);
    var buyUrl = W ? W.tcgplayerUrl(friendZoomWish || { name: c.name, number: c.number }) : "https://www.tcgplayer.com/search/pokemon/product?q=" + encodeURIComponent(c.name + " " + (c.number || ""));
    $("zoomInfo").innerHTML = "<h3>" + esc(c.name) + (c.variant ? ' <span class="var">· ' + esc(c.variant) + "</span>" : "") + "</h3>" +
      "<div>" + esc(c.setName) + (c.number ? " · #" + esc(c.number) : "") + (c.rarity ? " · " + esc(c.rarity) : "") + "</div>" +
      (chips ? '<div class="zchips">' + chips + "</div>" : "") +
      "<dl>" + (showPrices ? "<dt>Price</dt><dd>" + priceLine + "</dd>" : "") +
      "<dt>Copies</dt><dd>" + esc(c.qty) + (showPrices && c.qty > 1 && c.valueCents != null ? " (" + VB.money(c.valueCents) + " total)" : "") + "</dd>" +
      "<dt>Owner</dt><dd>" + (data.mine ? "You" : esc(data.ownerName)) + " (read-only)</dd></dl>" +
      '<div class="zact">' + (W && friendZoomWish
        ? '<button type="button" class="btn' + (onWish ? " wish-on" : " primary") + '" data-friend-wish="1">' + (onWish ? "On your wishlist ✓ (Remove)" : "+ Add to your wishlist") + "</button>"
        : '<button type="button" class="btn" data-wish-search="' + esc(c.name) + '">Search &amp; add to wishlist</button>') +
      '<a class="btn" href="' + esc(buyUrl) + '" target="_blank" rel="noopener noreferrer">Buy on TCGplayer ↗</a></div>';
    $("zoom").hidden = false;
  }

  // ---- Account tab ----
  function limitText(l) { return l.unknown ? "today's count didn't load" : l.limit == null ? "no daily limit" : l.remaining + " of " + l.limit + " left today"; }
  function account() {
    var v = $("accountView"), r = me.limits.refresh;
    v.innerHTML = '<section class="vb-panel"><h2>Account</h2>' +
      '<p class="vb-who">Signed in as <b>' + esc(session.email) + "</b>" + (me.isAdmin ? ' <span class="vb-badge">Admin</span>' : "") + "</p>" +
      (degraded ? '<p class="vb-err" role="alert">' + esc(degraded) + "</p>" : "") +
      '<div class="vb-box"><h3>Upload your PriceCharting collection</h3>' +
      '<p>On PriceCharting, open your collection and use <b>Export to CSV</b>, then pick that file here. ' +
      "It <b>replaces</b> your current collection, including cards you added on this site.</p>" +
      '<label class="vb-file"><input type="file" id="vbFile" accept=".csv,text/csv"><span>Choose CSV file</span></label>' +
      '<p class="vb-msg" id="vbUploadMsg" role="status"></p></div>' +
      (me.isAdmin ? '<div class="vb-box"><h3>Refresh prices</h3><p>Fetch current prices for your whole collection and look for images for cards that have none yet. Uploads count too: <span id="vbLeft">' + esc(limitText(r)) + "</span>.</p>" +
        '<button type="button" id="vbRefresh"' + (r.limit != null && r.remaining <= 0 ? " disabled" : "") + ">Refresh prices</button>" +
        '<p class="vb-msg" id="vbRefreshMsg" role="status"></p></div>'
        : '<div class="vb-box"><h3>Prices</h3><p>Prices refresh every night at 3 AM Eastern. Uploads: <span id="vbLeft">' + esc(limitText(r)) + '</span>.</p><p>Price lookups for cards you add: <span id="vbReq">' + esc(limitText(me.limits.requests || UNKNOWN)) +
          "</span>. One covers up to 20 new cards. If you run out, your cards still save and are priced overnight.</p></div>") +
      '<div class="vb-box"><button type="button" class="vb-quiet" id="vbSignOut">Sign out</button></div></section>';
    $("vbSignOut").addEventListener("click", signOut);
    api("GET", "/api/me").then(function (m) {   // counts may have changed in another tab or device
      me.limits = m.limits; var l = m.limits.refresh, left = $("vbLeft"), btn = $("vbRefresh");   // no button for USER
      if (left) left.textContent = limitText(l);
      if ($("vbReq")) $("vbReq").textContent = limitText(m.limits.requests || UNKNOWN);
      if (btn && l.limit != null && l.remaining <= 0) btn.disabled = true;
    }).catch(function () {});
    if ($("vbRefresh")) $("vbRefresh").addEventListener("click", function () {
      var b = this; b.disabled = true;
      api("POST", "/api/refresh", {}).then(function (out) { me.limits = out.limits; follow("vbRefreshMsg", "Refreshing prices"); $("vbLeft").textContent = limitText(out.limits.refresh); })
        .catch(function (e) { $("vbRefreshMsg").textContent = e.message; b.disabled = e.status === 429; });
    });
    $("vbFile").addEventListener("change", function () {
      var file = this.files[0], msg = $("vbUploadMsg"), input = this;
      if (!file) return;
      if (file.size > 4e6) { msg.textContent = "That file is over 4 MB; is it the collection export?"; return; }
      if (!confirm("Replace your collection with " + file.name + "?")) { input.value = ""; return; }
      msg.textContent = "Uploading…";
      file.text().then(function (text) { return api("POST", "/api/collection/upload", { filename: file.name, csv: text }); })
        .then(function (out) {
          me.limits = out.limits; $("vbLeft").textContent = limitText(out.limits.refresh);
          follow("vbUploadMsg", "Saved " + out.rows + " rows (" + out.cards + " cards in " + out.sets + " sets). Matching and pricing them");
        })
        .catch(function (e) { msg.textContent = e.message; })
        .then(function () { input.value = ""; });
    });
  }
  function follow(id, text, n) {   // poll the page build after an upload or refresh, then load the new data into the page
    n = n || 0;
    var el = $(id); if (!el) return;
    el.textContent = text + "…";
    api("GET", "/api/build/status").then(function (s) {
      if (s.state === "running" && (s.mode !== "images" || s.queued) && n < 450) return setTimeout(function () { follow(id, text, n + 1); }, 2000);
      if (!s.ok) { el.textContent = "That didn't work: " + (s.message || "the build failed"); return; }
      var pend = s.pending ? " " + s.pending + " card(s) wait on a price (the price service's daily limit); the next refresh retries them." : "";
      el.textContent = "Done. Updating your pages…";
      return window.VB.refreshData().then(function () {
        el.textContent = "Done. Your binder is up to date." + pend;
      }, function (e) {
        el.innerHTML = "Done, but your pages didn't update here (" + esc(e.message) + "). " + esc(pend) + '<button type="button" class="link" data-reload>Reload to see it</button>';
        var b = el.querySelector("[data-reload]"); if (b) b.addEventListener("click", function () { location.reload(); });
      }).then(function () {
        if (s.images && s.images.state === "running") { fillSeen = null; watchFill(); }
      });
    }).catch(function () { setTimeout(function () { follow(id, text, n + 1); }, 4000); });
  }

  // ---- Admin tab (the API checks the ADMIN group again on every call) ----
  function usageHtml(usage) {
    if (!usage) return "";
    return '<span class="vb-usage">' + [["refresh", "Refreshes"], ["requests", "JustTCG requests"]].map(function (k) {
      var l = usage[k[0]]; if (!l) return "";
      var full = l.limit != null && l.used >= l.limit;
      return '<span class="vb-chip' + (full ? " full" : "") + '">' + k[1] + " <b>" +
        (l.limit == null ? l.used + " · Unlimited" : l.used + " / " + l.limit) + "</b></span>";
    }).join("") + "</span>";
  }
  // JustTCG usage under the app's key: JustTCG's own counters (last reported) and the app's log per user.
  var ET = { timeZone: "America/New_York", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short" };
  function etTime(sec) { return sec ? new Date(sec * 1000).toLocaleString("en-US", ET) : "—"; }
  function nextUtcMidnight(sec) { var d = new Date(sec * 1000); return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate() + 1) / 1000; }
  function meter(label, q, note) {
    if (!q || q.limit == null) return "";
    var pct = Math.min(100, Math.round((q.used || 0) / q.limit * 100));
    return '<div class="vb-meter"><div><b>' + label + "</b> " + esc(q.used) + " / " + esc(q.limit) + " used · " + esc(q.remaining) + " left" +
      (note ? ' <span class="vb-meta">' + note + "</span>" : "") + '</div><div class="vb-bar"><span style="width:' + pct + '%"></span></div></div>';
  }
  // One key's panel: its plan, last report, daily and monthly meters, and what the app logged against it.
  function keyHtml(title, q, c, empty, now) {
    var body = !q ? "<p>" + empty + "</p>" :
      "<p>Plan <b>" + esc(q.plan || "?") + "</b> · as of " + esc(etTime(q.at)) + (q.perMinute ? " · " + esc(q.perMinute) + " requests a minute" : "") + "</p>" +
      meter("Today", q.daily, (q.daily.resetSince ? "reset since the last report · " : "") + "resets " + esc(etTime(nextUtcMidnight(now)))) +
      meter("This billing month", q.monthly, "resets on your JustTCG billing date");
    var spent = q && ((!q.daily.resetSince && q.daily.remaining === 0) ? "out of requests today" : q.monthly && q.monthly.remaining === 0 ? "out of requests this month" : "");
    var rec = "";
    if (c && c.jtMonth != null) rec += "Since " + esc(etTime(c.since)) + " the app logged " + esc(c.appMonth) + " requests; " +
      (c.outsideMonth ? "<b>JustTCG counted " + esc(c.outsideMonth) + " more from outside the app</b>" : "JustTCG counted none from outside the app") + ".";
    if (c && c.jtToday != null) rec += " Today: JustTCG " + esc(c.jtToday) + ", app " + esc(c.appToday) + (c.outsideToday ? " (" + esc(c.outsideToday) + " outside)" : "") + ".";
    return '<div class="vb-key"><h3>' + title + (spent ? ' <span class="vb-badge warn">' + spent + "</span>" : "") + "</h3>" + body +
      (rec ? '<p class="vb-sub">' + rec + "</p>" : "") + "</div>";
  }
  function justtcgHtml(r) {
    var T = ["nightly", "manual", "upload", "card-change", "check"], b = r.backup || {};
    var head = '<div class="vb-keys">' +
      keyHtml("Primary key", r.quota, r.reconcile, "No usage reported yet. It's recorded from the next refresh, or use Check now.", r.now) +
      keyHtml("Backup key", b.quota, b.reconcile, b.configured ? "Not checked yet. It's used for nightly refreshes, and when the primary key is out of requests or rejected; use Check now to see its quota." :
        "No backup key set up. Add one for nightly refreshes and to fail over when the primary runs out (see docs/hosting.md).", r.now) + "</div>";
    var rows = r.users.map(function (u) {
      return "<tr><td>" + esc(u.name) + '</td><td class="r">' + u.today + '</td><td class="r">' + u.month + "</td>" +
        T.map(function (t) { return '<td class="r">' + (u.byTrigger[t] || 0) + "</td>"; }).join("") +
        "<td>" + (u.last ? esc(etTime(u.last.at)) + " · " + esc(u.last.trigger) + " · " + esc(u.last.requests) + " req, " + esc(u.last.cards) + " cards" : "—") + "</td></tr>";
    }).join("");
    var n = r.nightly;
    return head +
      '<div class="vb-scroll"><table class="vb-table"><thead><tr><th>User</th><th class="r">Today</th><th class="r">Month</th>' +
      T.map(function (t) { return '<th class="r">' + esc(t) + "</th>"; }).join("") + "<th>Last run</th></tr></thead><tbody>" + rows +
      '<tr class="vb-total"><td>All users</td><td class="r">' + r.app.today + '</td><td class="r">' + r.app.month + '</td><td colspan="' + T.length + '"></td><td></td></tr>' +
      '<tr><td>Nightly job</td><td class="r">' + n.today + '</td><td class="r">' + n.month + '</td><td colspan="' + T.length + '"></td><td>' +
      (n.last ? esc(etTime(n.last.at)) + " · " + esc(n.last.requests) + " req, " + esc(n.last.cards) + " cards" : "—") + "</td></tr>" +
      "</tbody></table></div>" + '<p class="vb-sub">Requests in the app\'s UTC month (' + esc(r.month) + "); counts are JustTCG requests (one per up to 20 cards).</p>";
  }
  function checkMsg(out) {
    var bad = Object.keys(out.errors || {}).map(function (k) { return k + " key: " + out.errors[k]; });
    return (out.checked ? "Updated." : "Checked less than a minute ago.") + (bad.length ? " " + bad.join("; ") + "." : "");
  }
  function justtcg(out) { $("vbJt").innerHTML = justtcgHtml(out); }
  function admin() {
    var v = $("adminView");
    v.innerHTML = '<section class="vb-panel"><h2>JustTCG usage</h2><p class="vb-sub">The backup JustTCG key is used for nightly refreshes. Other price requests use the primary key and move to the backup when it is out of requests or rejected. Viewing this costs no requests.</p>' +
      '<div id="vbJt">Loading…</div><button type="button" class="vb-quiet" id="vbJtCheck">Check now (1 request per key)</button> <span class="vb-meta" id="vbJtMsg"></span></section>' +
      '<section class="vb-panel"><h2>Users</h2><p class="vb-sub">Revoking access turns the account off and signs it out everywhere. ' +
      "Invite people with the AWS CLI (see docs/hosting.md). Usage is for today and resets at midnight UTC. JustTCG requests are the ones a user\u2019s own adds and uploads made, not the nightly refresh; at the limit, saving still works and new cards wait for the nightly refresh to be priced.</p><div id=\"vbUsers\" class=\"vb-users\">Loading…</div></section>";
    api("GET", "/api/admin/justtcg").then(justtcg).catch(function (e) { $("vbJt").textContent = e.message; });
    $("vbJtCheck").addEventListener("click", function () {
      var b = this; b.disabled = true;
      api("POST", "/api/admin/justtcg/check", {}).then(function (out) { justtcg(out); $("vbJtMsg").textContent = checkMsg(out); })
        .catch(function (e) { $("vbJtMsg").textContent = e.message; }).then(function () { b.disabled = false; });
    });
    api("GET", "/api/admin/users").then(function (out) {
      $("vbUsers").innerHTML = out.users.length ? out.users.map(function (u) {
        var self = u.sub === out.me, status = u.status === "FORCE_CHANGE_PASSWORD" ? "invited, hasn't signed in" : u.status.toLowerCase().replace(/_/g, " ");
        return '<div class="vb-user' + (u.enabled ? "" : " off") + '"><div><b>' + esc(u.email || u.username) + "</b>" +
          '<span class="vb-meta">' + esc((u.groups.join(", ") || "no group") + " · " + status + (u.enabled ? "" : " · access revoked")) + "</span>" +
          usageHtml(u.usage) + "</div>" +
          (self ? '<span class="vb-meta">you</span>' : '<button type="button" data-user="' + esc(u.username) + '" data-act="' + (u.enabled ? "disable" : "enable") + '"' +
            (u.enabled ? ' class="danger"' : "") + ">" + (u.enabled ? "Revoke access" : "Restore access") + "</button>") + "</div>";
      }).join("") : "No users yet.";
    }).catch(function (e) { $("vbUsers").textContent = e.message; });
    v.onclick = function (ev) {
      var b = ev.target.closest("button[data-user]"); if (!b) return;
      var act = b.getAttribute("data-act");
      if (act === "disable" && !confirm("Revoke access for this user? They are signed out everywhere.")) return;
      b.disabled = true;
      api("POST", "/api/admin/users/" + encodeURIComponent(b.getAttribute("data-user")) + "/" + act, {}).then(admin)
        .catch(function (e) { alert(e.message); b.disabled = false; });
    };
  }

  // ---- start ----
  try { var saved = JSON.parse(localStorage.getItem(RT_KEY) || "null"); if (saved) { session.refresh = saved.rt; session.email = saved.email || ""; } } catch (e) {}
  if (session.refresh) { busy("Signing you in…"); renew().then(boot).catch(function () { showLogin(); }); }
  else showLogin();
})();
