// Hosted site: sign in with Cognito (email + password, first-login password change), then load this user's page data
// and the app scripts. Adds an Account tab (upload a PriceCharting CSV, refresh prices, sign out) and, for admins, an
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
      return { isAdmin: false, groups: [], hasCollection: null, limits: { refresh: UNKNOWN, change: UNKNOWN } };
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
    var tabs = document.querySelector(".tabs");
    tabs.insertAdjacentHTML("beforeend", '<button data-tab="account" role="tab">Account</button>' + (me.isAdmin ? '<button data-tab="admin" role="tab">Admin</button>' : ""));
    var foot = $("foot");
    foot.insertAdjacentHTML("beforebegin", '<main id="accountView" hidden></main>' + (me.isAdmin ? '<main id="adminView" hidden></main>' : ""));
    return C.scripts.reduce(function (p, s) { return p.then(function () { return script(s); }); }, Promise.resolve()).then(function () {
      if (!window.VB) throw new Error("the page data didn't load");
      window.VB.registerTab("account", "accountView", account, "account");
      if (me.isAdmin) window.VB.registerTab("admin", "adminView", admin, "admin");
      var h = location.hash.slice(1);
      if (h === "account" || (h === "admin" && me.isAdmin)) window.VB.showTab(h);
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
  function newImages() {   // load the rebuilt page data without replacing the running app's copy
    var keep = window.BINDER_DATA;
    api("GET", "/api/collection/view").then(function (v) { return v.url && script(v.url); }).then(function () {
      var fresh = window.BINDER_DATA, found = {};
      window.BINDER_DATA = keep;
      if (!fresh || fresh === keep) return;
      fresh.entries.forEach(function (e) { if (e.images && e.images.length) found[e.key] = e.images; });
      window.VB.addImages(found);
    }).catch(function (e) { window.BINDER_DATA = keep; console.warn("new images not loaded:", e.message); });
  }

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
        if (c && this === window.localStorage) { clearTimeout(c.timer); c.timer = setTimeout(function () { push(c, v); }, 1200); }
      };
    });
  }
  function push(c, text) {
    var body = {}; try { body[c.field] = JSON.parse(text); } catch (e) { return; }
    api("PUT", c.path, body).catch(function (e) { console.warn(c.path + " not saved:", e.message); });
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
        : '<div class="vb-box"><h3>Prices</h3><p>Prices refresh every night at 3 AM Eastern. Uploads: <span id="vbLeft">' + esc(limitText(r)) + "</span>.</p></div>") +
      '<div class="vb-box"><button type="button" class="vb-quiet" id="vbSignOut">Sign out</button></div></section>';
    $("vbSignOut").addEventListener("click", signOut);
    api("GET", "/api/me").then(function (m) {   // counts may have changed in another tab or device
      me.limits = m.limits; var l = m.limits.refresh, left = $("vbLeft"), btn = $("vbRefresh");   // no button for USER
      if (left) left.textContent = limitText(l);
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
  function follow(id, text, n) {   // poll the page build after an upload or refresh, then offer a reload
    n = n || 0;
    var el = $(id); if (!el) return;
    el.textContent = text + "…";
    api("GET", "/api/build/status").then(function (s) {
      if (s.state === "running" && (s.mode !== "images" || s.queued) && n < 450) return setTimeout(function () { follow(id, text, n + 1); }, 2000);
      if (s.images && s.images.state === "running") { fillSeen = null; watchFill(); }
      el.innerHTML = s.ok ? "Done. " + (s.pending ? esc(s.pending) + " card(s) wait on a price (the price service's daily limit); the next refresh retries them. " : "") +
        '<button type="button" class="link" data-reload>Reload to see it</button>' : "That didn't work: " + esc(s.message || "the build failed");
      var b = el.querySelector("[data-reload]"); if (b) b.addEventListener("click", function () { location.reload(); });
    }).catch(function () { setTimeout(function () { follow(id, text, n + 1); }, 4000); });
  }

  // ---- Admin tab (the API checks the ADMIN group again on every call) ----
  function usageHtml(usage) {
    if (!usage) return "";
    return '<span class="vb-usage">' + [["refresh", "Refreshes"], ["change", "Card changes"]].map(function (k) {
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
  function justtcgHtml(r) {
    var q = r.quota, c = r.reconcile, T = ["nightly", "manual", "upload", "card-change", "check"];
    var head = !q ? "<p>No JustTCG usage reported yet. It's recorded from the next refresh, or use Check now.</p>" :
      "<p>Plan <b>" + esc(q.plan || "?") + "</b> · as of " + esc(etTime(q.at)) + (q.perMinute ? " · " + esc(q.perMinute) + " requests a minute" : "") + "</p>" +
      meter("Today", q.daily, (q.daily.resetSince ? "reset since the last report · " : "") + "resets " + esc(etTime(nextUtcMidnight(r.now)))) +
      meter("This billing month", q.monthly, "resets on your JustTCG billing date");
    var rec = "";
    if (c && c.jtMonth != null) rec += "Since " + esc(etTime(c.since)) + " the app logged " + esc(c.appMonth) + " requests; " +
      (c.outsideMonth ? "<b>JustTCG counted " + esc(c.outsideMonth) + " more from outside the app</b>" : "JustTCG counted none from outside the app") + ".";
    if (c && c.jtToday != null) rec += " Today: JustTCG " + esc(c.jtToday) + ", app " + esc(c.appToday) + (c.outsideToday ? " (" + esc(c.outsideToday) + " outside)" : "") + ".";
    var rows = r.users.map(function (u) {
      return "<tr><td>" + esc(u.name) + '</td><td class="r">' + u.today + '</td><td class="r">' + u.month + "</td>" +
        T.map(function (t) { return '<td class="r">' + (u.byTrigger[t] || 0) + "</td>"; }).join("") +
        "<td>" + (u.last ? esc(etTime(u.last.at)) + " · " + esc(u.last.trigger) + " · " + esc(u.last.requests) + " req, " + esc(u.last.cards) + " cards" : "—") + "</td></tr>";
    }).join("");
    var n = r.nightly;
    return head + (rec ? '<p class="vb-sub">' + rec + "</p>" : "") +
      '<div class="vb-scroll"><table class="vb-table"><thead><tr><th>User</th><th class="r">Today</th><th class="r">Month</th>' +
      T.map(function (t) { return '<th class="r">' + esc(t) + "</th>"; }).join("") + "<th>Last run</th></tr></thead><tbody>" + rows +
      '<tr class="vb-total"><td>All users</td><td class="r">' + r.app.today + '</td><td class="r">' + r.app.month + '</td><td colspan="' + T.length + '"></td><td></td></tr>' +
      '<tr><td>Nightly job</td><td class="r">' + n.today + '</td><td class="r">' + n.month + '</td><td colspan="' + T.length + '"></td><td>' +
      (n.last ? esc(etTime(n.last.at)) + " · " + esc(n.last.requests) + " req, " + esc(n.last.cards) + " cards" : "—") + "</td></tr>" +
      "</tbody></table></div>" + '<p class="vb-sub">Requests in the app\'s UTC month (' + esc(r.month) + "); counts are JustTCG requests (one per up to 20 cards).</p>";
  }
  function justtcg(out) { $("vbJt").innerHTML = justtcgHtml(out); }
  function admin() {
    var v = $("adminView");
    v.innerHTML = '<section class="vb-panel"><h2>JustTCG usage</h2><p class="vb-sub">Everyone\'s price requests share one JustTCG key. Viewing this costs no requests.</p>' +
      '<div id="vbJt">Loading…</div><button type="button" class="vb-quiet" id="vbJtCheck">Check now (1 request)</button> <span class="vb-meta" id="vbJtMsg"></span></section>' +
      '<section class="vb-panel"><h2>Users</h2><p class="vb-sub">Revoking access turns the account off and signs it out everywhere. ' +
      "Invite people with the AWS CLI (see docs/hosting.md). Usage is for today and resets at midnight UTC.</p><div id=\"vbUsers\" class=\"vb-users\">Loading…</div></section>";
    api("GET", "/api/admin/justtcg").then(justtcg).catch(function (e) { $("vbJt").textContent = e.message; });
    $("vbJtCheck").addEventListener("click", function () {
      var b = this; b.disabled = true;
      api("POST", "/api/admin/justtcg/check", {}).then(function (out) { justtcg(out); $("vbJtMsg").textContent = out.checked ? "Updated." : "Checked less than a minute ago."; })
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
