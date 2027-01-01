# Virtual Binder on AWS: hosted, multi-user design

Status: **in production** at [myvirtualbinder.com](https://myvirtualbinder.com) (SST stage `prod`, OpenTofu infra). Updated 2026-12-03 to match the code on this branch. The longer 2026-11-18 proposal this replaces is in git history (`git show ed4311a:docs/design/aws-multi-user.md`); [section 10](#10-changes-from-the-2026-11-18-proposal) lists where the build differs from it. Setup and day-to-day steps are in [docs/hosting.md](../hosting.md).

## 1. Scope

- **Invite-only, for friends**, on the free JustTCG tier. An admin creates every account; there is no sign-up and no self-service password reset.
- Each user has their own collection: they upload their own PriceCharting CSV, then add, edit and remove cards on the site. Every existing tab (set binder, Pokédex, My Binders, Value, Set Completion, Add cards) works as it does locally.
- The local mode is unchanged: `python3 scripts/build.py` and `python3 scripts/serve.py` need no AWS and no account.
- Not in scope: open sign-up, paid JustTCG (see [section 11](#11-future-paid-justtcg-plan)), native apps, graded-card pricing.

## 2. Architecture

```mermaid
flowchart LR
    B["Browser<br/>(iPhone Safari too)"] -- "sign in<br/>USER_PASSWORD_AUTH" --> COG["Cognito user pool<br/>groups ADMIN / USER"]
    B -- "myvirtualbinder.com" --> CF["CloudFront router (SST)"]
    CF -- "/*" --> SITE[("site bucket<br/>OAC, private")]
    CF -- "/api/*" --> APIGW["HTTP API<br/>Cognito JWT authorizer"]
    APIGW --> API["ApiHandler Lambda<br/>Python 3.12"]
    API -- "async invoke" --> BLD["Builder Lambda<br/>runs scripts/build.py"]
    CRON["NightlyRefresh Cron<br/>08:00 UTC / 3 AM ET"] --> BLD
    API --> DDB[("DynamoDB<br/>app table")]
    BLD --> DDB
    API --> S3[("data bucket<br/>private")]
    BLD --> S3
    BLD --> SM["Secrets Manager<br/>JustTCG, PkmnPrices keys"]
    B -- "presigned GET<br/>binder-data.js" --> S3
```

Ownership is split by how often things change:

| Owned by OpenTofu (`infra/`) | Owned by SST (`sst.config.ts`) |
| --- | --- |
| Route 53 zone, Cognito pool + web client + groups, DynamoDB table, data bucket, Secrets Manager secrets, SSM parameters `/virtual-binder/<stage>/*` | HTTP API and JWT authorizer, `ApiHandler`, `Builder` and `NightlyRefresh` Lambdas and their IAM, CloudFront router, site bucket, ACM certificate and DNS records |

SST reads every id it needs from SSM, so the two never share state files. Only the `prod` stage gets the domain.

**Python Lambdas reuse `scripts/`.** The builder runs `scripts/build.py` as a subprocess against the user's CSV, and the API wraps `scripts/serve.py`'s `make_service` for search, add, edit and remove. CSV parsing, matching, pricing and the page data are the same code as the local app, so the two can't drift. The hosted build passes `--sets none`. Full builds fetch PriceCharting photos only for cards with no card-database image, capped per build (see section 6); change builds pass `--no-pc-photos`.

## 3. Data

**DynamoDB** (one table, `PK = USER#<sub>`, on-demand billing, TTL on `expiresAt`):

| `SK` | Holds |
| --- | --- |
| `PROFILE` | `disabled` flag set by an admin |
| `BUILD` | build state machine: `idle`/`running`, mode, a queued follow-up, counts |
| `LIMIT#<kind>#<UTC day>` | daily counter for `refresh` or `trade`; expires 3 days later |
| `FILL` | the last upload's image fill: job (upload stamp), `running`/`done`/`stopped`, runs used, cards to check / checked / found |
| `BINDERS` | My Binders store |
| `PICKS` | Pokédex picks: `{dex number: entry key}` (`""` clears a default) |

**S3** (data bucket): `users/<sub>/collection.csv`, `users/<sub>/binder-data.js`, `users/<sub>/history/<date>.json` (one value snapshot per UTC day), `users/<sub>/images.json` (images found for cards the databases had none for), `uploads/<sub>/<stamp>.csv` (raw uploads, kept 30 days) and `shared/` (a lookup cache and the TCGplayer id registry, which hold no user data; PriceCharting-derived cache files are left out; overlapping builds merge into them with conditional writes, newest record first; `shared/justtcg/` holds the usage quota snapshot and monthly request log, never the key). The `<sub>` always comes from the verified token.

## 4. API

All routes are under `/api`. Everything except `GET /api/health` needs a Cognito access token.

| Route | Does |
| --- | --- |
| `GET /api/me` | groups, today's usage and limits, build state |
| `GET /api/collection/view` | short presigned URL for the user's `binder-data.js` |
| `POST /api/collection/upload` | replace the collection with a PriceCharting CSV (counts as a refresh; still uses the 24-hour JustTCG cache) |
| `POST /api/refresh` | ADMIN only: re-price the collection, always refetching JustTCG |
| `GET /api/catalog/search`, `POST/PATCH/DELETE /api/collection/entries[/<key>]` | same contract as `scripts/serve.py`, so `add.js` is unchanged. Search is TCGdex; it does not call JustTCG |
| `GET/PUT /api/binders`, `GET/PUT /api/picks` | My Binders and Pokédex picks, per user |
| `GET /api/admin/users` | ADMIN: every user with groups, status and today's usage vs. limits |
| `GET /api/admin/justtcg` | ADMIN: last reported JustTCG quota and the app's per-user request log (no JustTCG call) |
| `POST /api/admin/justtcg/check` | ADMIN: one light JustTCG call (`GET /v1/games`) for a fresh quota |
| `POST /api/admin/users/<username>/disable\|enable` | ADMIN: revoke or restore access |

Collection edits use S3 conditional writes (`If-Match` / `If-None-Match`), so two tabs editing at once get a `409` instead of losing a change.

## 5. Authentication and access

- The browser calls Cognito directly: `InitiateAuth` with `USER_PASSWORD_AUTH` over HTTPS, `RespondToAuthChallenge` for `NEW_PASSWORD_REQUIRED` on first sign-in, `REFRESH_TOKEN_AUTH` to renew and `RevokeToken` on sign-out. SRP was considered and not needed.
- Pool: admin-only account creation, email as username, 12-character passwords with upper, lower and digit, 7-day temporary passwords, admin-only recovery, built-in Cognito email (50 a day). The Cognito tier is left at the default (Essentials, free up to 10,000 monthly users).
- Checks on every request: API Gateway verifies the JWT signature, issuer, client and expiry. The handler then requires an access token from this client and membership of `ADMIN` or `USER`. `/api/admin/*` needs `ADMIN`, checked from the token's groups on the server, not just hidden in the UI.
- Revoking does `AdminDisableUser` plus `AdminUserGlobalSignOut`, and sets `PROFILE.disabled`. The handler refuses a disabled user on the next request, so revoking works even while an issued access token is still valid. An admin can't revoke themselves.

## 6. Builds and the price budget

- A build is one run of `build.py` for one user. **Change** builds (after an add, edit or remove) use `--price-new-only`: they price only never-priced cards, and cards new to the collection (or to that condition) whose cached price is over 24 hours old, and spend at most 3 JustTCG and 3 PkmnPrices requests. They never replace a price with one looked up earlier: snapshots and `wishlistPrices` carry the time of each lookup (`at`). **Full** builds spend at most 30 JustTCG requests (`FULL_MAX_JUSTTCG_REQUESTS`).
- Nightly and manual **Refresh prices** pass `--refresh-prices`: they ignore the 24-hour JustTCG cache and refetch every card. A CSV upload is also a full build, but it still uses the cache. The JustTCG key stays in Secrets Manager; the browser never sees it.
- If a refetch gets no fresh quote (empty answer, error, or a failed match), the last listed JustTCG price from a previous snapshot is kept and labelled **last listed**. PriceCharting is used only when there is no previous JustTCG price; the value is never forced to $0 if one is on file.
- A nightly SST Cron (`NightlyRefresh` in `sst.config.ts`, 08:00 UTC / 3 AM ET) starts that same always-refetch full build for every account with a collection. It doesn't count against `USER` daily limits. Disabled accounts are skipped.
- Images: for cards matched without an image, a full build asks the card databases again for up to 60 cards, fetches up to 40 PriceCharting photos, and stops after 150 seconds (`--fill-images 60 --max-pc-photos 40 --fill-seconds 150`). Results go to `users/<sub>/images.json`, restored before every build and never put in the shared cache. Change builds use only images found earlier (`--no-pc-photos --fill-images 0`). The builder logs one line of counts per build, no card names.
- Upload image fill: after an upload's full build, the builder runs **images** builds (`--price-new-only` with 0 JustTCG / PkmnPrices requests, no lookup caps, `--fill-seconds 120`, failures skipped for the job) under the same lock until no card is left unchecked. Queued change or full builds run first. With under 7 minutes of Lambda time left it invokes itself asynchronously (`{"mode": ""}`); one upload gets at most 4 invocations (`FILL_ROUNDS`, about an hour, ~3,600 GB-s), and a build that checks fewer than 5 new cards ends the fill. `GET /api/build/status` reports `images: {state, need, checked, found}`; `running` with no update for 20 minutes reads as `paused`, and the user's next build continues it. The fill isn't a refresh, so it doesn't count against the daily limit.
- One build per user at a time (a DynamoDB lock with a queued follow-up; a full build queued behind a change wins). A build stuck for 20 minutes is restarted.
- The per-user lock and the per-build request caps above keep spending of the free JustTCG quota (100 requests a day) in check. An optional `BUILDER_RESERVED_CONCURRENCY` caps builds across all users; it's off by default because new accounts have a 10-concurrency Lambda quota and can't reserve any.

## 7. Limits and admin usage view

| Group | Refreshes a day | JustTCG requests a day |
| --- | --- | --- |
| `USER` | 3 CSV uploads (`REFRESH_DAILY_LIMIT`). **Refresh prices** is admin-only | 65 (`REQUEST_DAILY_LIMIT`), not counting the nightly refresh |
| `ADMIN` | unlimited (still counted) | unlimited (still counted) |

Counters reset at midnight UTC. The increment is conditional, so two requests at once can't both take the last one, and a request that fails validation costs nothing. JustTCG requests have no counter of their own: they're summed from the usage log, and the builder caps each build at what the user has left (its builds run one at a time), so a change is always saved and only its prices wait. Trade offers are capped at 100 a day. The Admin tab shows each user's counts for today against their limits, with **Unlimited** for admins.

It also shows JustTCG usage under the app's one key: JustTCG's own daily and monthly counters (the billing-month meter, for example 66/1000) as last reported, and the app's log per user and trigger. A "request" is one HTTP call (up to 20 cards on the free tier). Only runs that sent at least one request are logged, so a 0-request nightly does not appear. **Check now** is logged as one app request; JustTCG may not count `GET /v1/games` against its billing meter. Viewing the tab costs no JustTCG request.

## 8. Security, IAM and retention

- **Buckets:** nothing is public. The data bucket has Block Public Access on and is read only by the Lambdas and through short presigned URLs (5 minutes). The site bucket is read only by CloudFront through origin access control. The data bucket uses SSE-S3, bucket-owner-enforced ownership and a TLS-only bucket policy.
- **Least privilege:** the `ApiHandler` Lambda gets `GetItem`/`PutItem`/`UpdateItem` on the table; `GetObject`/`PutObject` on `users/*`, `uploads/*`, the shared lookup files and `shared/justtcg/*`; `InvokeFunction` on the builder; `GetSecretValue` on the JustTCG secret (for admin **Check now** only); and the seven Cognito admin actions it uses, on this pool only. The `Builder` gets the same table actions, `GetObject`/`PutObject` on `users/*` and `shared/*`, `GetSecretValue` on both price-API secrets, and `InvokeFunction` on itself (to continue an image fill). That grant names `<app>-<stage>-BuilderFunction-*`, since the function's own ARN would be a dependency cycle with its role. Both get `ListBucket` on the data bucket: without it S3 answers a read of a missing key with 403 instead of 404, which broke new users. A prefix condition can't be used, because `GetObject` requests carry no `s3:prefix`; listing shows key names only. Keys never go to the browser; the builder puts them only in the build subprocess's environment.
- **Secrets Manager** holds the API keys (created empty by OpenTofu, filled by hand).
- **Browser:** a strict Content-Security-Policy (no inline scripts except the hashed theme bootstrap), refresh token in `localStorage`, access token in memory only.
- **Retention:** S3 versioning with noncurrent versions expiring after 30 days, raw uploads expiring after 30 days, and DynamoDB point-in-time recovery. Both cost close to nothing at this size and cover accidental overwrites. The table and pool have deletion protection, and SST keeps its resources on removal in `prod`.

## 9. DNS

The domain stays registered at GoDaddy. OpenTofu creates the Route 53 hosted zone; GoDaddy's name servers are switched to the zone's four `awsdns` servers ("I'll use my own nameservers"); SST then adds the certificate validation and site records. Exact steps are in [docs/hosting.md](../hosting.md#3-point-godaddy-at-route-53).

## 10. Changes from the 2026-11-18 proposal

| Proposal | As built | Why |
| --- | --- | --- |
| API keys in SSM SecureString | Secrets Manager | per-secret access control and rotation; keys stay out of SSM listings |
| TypeScript Lambdas porting the Python | Python 3.12 Lambdas reusing `scripts/` | one implementation for local and hosted, nothing to keep in sync |
| Disconnect from PriceCharting; own collection model in DynamoDB | the user's PriceCharting CSV stays the collection, stored per user in S3; PriceCharting photos only for cards with no database image, capped per refresh | keeps every existing tab and parsing rule working unchanged |
| Three tables, nightly refresh, shared price planner | one table; a nightly SST Cron plus admin **Refresh prices** (both always refetch JustTCG); CSV uploads and change builds still use the cache / `--price-new-only`; per-build request caps; no shared price planner | simpler, and enough for invite-only use on the free tier |
| Picks and binders ported later | My Binders and Pokédex picks saved per user from the start | follow the user across devices |
| Generic CSV import, needs-review queue, CSV/JSON export | not built | PriceCharting export only for now |

## 11. Future: paid JustTCG plan

Unchanged from the proposal; vendor figures were read on 2026-11-18, so re-check them before subscribing. Moving to a paid plan here means a new key in Secrets Manager, raising `FULL_MAX_JUSTTCG_REQUESTS` and the builder's concurrency, and making the JustTCG batch size (20 on the free tier, 100 on paid) configurable.

### 11.1 Plans and headline numbers

| Plan | Price | Requests / month | Requests / day | Requests / minute | Cards per request | Support |
| --- | --- | --- | --- | --- | --- | --- |
| Free | $0 | 1,000 | 100 | 10 | 20 | basic |
| **Starter** | **$19/mo + tax** (about $0.0019 per request) | 10,000 | 1,000 | 50 | 100 | basic |
| Professional | $49/mo + tax (about $0.00098 per request) | 50,000 | 5,000 | 100 | 100 | priority |
| Enterprise | $149/mo + tax | 500,000 | 50,000 | 500 | 200 | highest, plus priority routing |

Other facts from the same pages:

- One HTTP call is one request, whatever the batch size. Limits reset daily at 00:00 UTC and monthly on the billing date. A per-minute breach returns `429`; a monthly breach means upgrading to continue. The pricing FAQ says nothing is silently truncated and there are no surprise overage charges, so spend is a flat plan fee and exhausting the quota costs staleness, not money.
- Annual billing is 10x the monthly price ($190, $490 or $1,490 a year plus tax). A 14-day money-back guarantee applies to paid plans. Upgrades take effect once payment is confirmed.
- **Every paid tier carries a commercial license**: show prices to users, derive analytics, cache server-side with no retention limit while the subscription is active, combine with other sources. The boundary: no reselling the raw data as a feed and no competing price API. The free tier stays personal and non-commercial (details in Section 7 of their Terms, which this document has not reviewed in full **(verify)**).
- The API reports usage in every response (`_metadata`: plan name, monthly and daily limits, used and remaining counts, per-minute limit) on the v1 API the code uses today. The v2 beta reports usage in `RateLimit` response headers instead **(verify before any v2 migration)**.
- Documented errors: `401` bad or revoked key, `403` plan not active (`SUBSCRIPTION_REQUIRED`), `429` per-minute limit (`RATE_LIMIT_EXCEEDED`), and the codes `DAILY_LIMIT_EXCEEDED` and `REQUEST_LIMIT_EXCEEDED`. Retry guidance: exponential backoff with jitter from about 1 s up to about 30 s, honoring `Retry-After`. The existing `net.request_json` already does this for 429.

**Batch size note.** The 20-card batch in the current code is the *free* tier's limit. Starter and Professional allow 100 cards per request and Enterprise 200, so the paid plan is cheaper per card, not just bigger. The batch size must come from the plan, not a constant.

### 11.2 When to upgrade

Upgrade when **any** of these holds:

| Trigger | Threshold | Why |
| --- | --- | --- |
| **Audience or money.** The app opens beyond invited friends, has public sign-up, or charges anyone | immediately, before it happens | free tier is personal and non-commercial; the paid tiers carry the commercial license |
| **Cards.** Distinct owned card+condition pairs | above about 1,700 for two weeks (80% of the 2,170-pair free capacity on the tiered mix) | tail prices start going stale past the planned intervals |
| **Users.** Invited users | more than about 8-10 | the free tier supports about 8 average collections  |
| **Request budget.** Monthly use | projected above 80% of 1,000 by day 20, or the 100-per-day cap reached on 3 or more days in a month | no headroom for retries or new imports |
| **Freshness.** Share of on-demand lookups deferred ("price pending") | above 10% for a week | new cards are waiting too long for a first price |
| **Wanting daily prices for everything.** | more than about 600 pairs | the free tier fits about 600 pairs refreshed daily |

**Which tier.** Start on **Starter ($19/mo)**. At 100 cards per request it covers about 900,000 lookups a month after a 10% reserve, which is about 30,000 pairs refreshed daily or about 108,000 pairs on the tiered mix . Rough sizing, assuming 250 priced pairs per user and no overlap between users (a worst case; overlap helps):

| Users | Pairs | Lookups per month (tiered, 8.3 per pair) | Requests per month at 100 per request | Plan |
| --- | --- | --- | --- | --- |
| 100 | 25,000 | about 207,000 | about 2,100 | Starter |
| 400 | 100,000 | about 830,000 | about 8,300 | edge of Starter (9,000 planner requests after reserve); plan for Professional |
| 1,000 | 250,000 | about 2,075,000 | about 20,750 | Professional (45,000 planner requests after reserve) |

Professional ($49) is the next step for more than about 80,000 pairs, or if priority support matters. Starter's 1,000 requests a day and 50 a minute are not a constraint at this scale (the nightly run uses well under 100 requests). Enterprise only matters past hundreds of thousands of pairs.

**Cost.** Starter adds $19 a month ($190 a year, saving two months) on top of about $2 of AWS, so a 100-user deployment is about $21 a month, or about $0.21 per user. Subscribe monthly first, then switch to annual once usage is stable (the pricing page says a monthly plan can be switched to annual at any time). Tax is added at checkout.

