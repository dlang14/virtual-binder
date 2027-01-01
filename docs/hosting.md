# Hosting Virtual Binder on AWS

The hosted site at `myvirtualbinder.com` gives each invited person their own binder, built from their own PriceCharting export. Nothing here changes the local app: `python3 scripts/serve.py` and `python3 scripts/build.py` work as before.

## How it fits together

| Piece | Owned by | What it does |
| --- | --- | --- |
| Route 53 hosted zone | OpenTofu (`infra/modules/dns`) | DNS for `myvirtualbinder.com`. The domain stays registered at GoDaddy, which points at this zone's name servers. |
| Cognito user pool, web client, `ADMIN` and `USER` groups | OpenTofu (`infra/modules/auth`) | Sign-in. Only an admin can create accounts; there's no sign-up or self-service password reset. |
| DynamoDB table | OpenTofu (`infra/modules/data`) | Per-user profile, build status, daily counters, My Binders, Pokédex picks and trades. |
| S3 bucket (private, Block Public Access on) | OpenTofu (`infra/modules/storage`) | Each user's CSV, `binder-data.js` and price history, plus a shared lookup cache with no user data. |
| Secrets Manager secrets | OpenTofu (`infra/modules/secrets`) | The JustTCG (primary and optional backup) and PkmnPrices API keys. Created empty; you add the values. |
| SSM parameters under `/virtual-binder/<stage>/` | OpenTofu | Every id SST needs. |
| HTTP API (API Gateway) with a Cognito JWT authorizer, `ApiHandler` and `Builder` Lambdas | SST (`sst.config.ts`) | The API is `hosted/vb_hosted/api.py`; the builder runs `scripts/build.py` for one user at a time. |
| `NightlyRefresh` Cron | SST (`sst.config.ts`) | Starts a full **Refresh prices** for every account at 08:00 UTC (3 AM ET). |
| CloudFront router, site bucket and certificate | SST | Serves the page at the domain and sends `/api/*` to the API. The site bucket is private and read through CloudFront origin access control. |

The browser signs in straight against Cognito with username and password (`USER_PASSWORD_AUTH`, over HTTPS); first-time users must choose a new password. My Binders and Pokédex picks are saved to the account, so they follow you between devices. Every API call carries the Cognito access token. API Gateway checks the signature; the handler also requires an access token from this client, membership of `ADMIN` or `USER`, and `ADMIN` for `/api/admin/*`. A revoked account is refused on its next request, even with a token that hasn't expired yet.

### Limits

- `USER`: 3 CSV uploads, 65 JustTCG requests and 100 trade offers a day. Counters reset at midnight UTC. The requests are the ones the user's own adds, edits and uploads make (one prices up to 20 new cards), counted from the usage log below; the nightly refresh's aren't counted. Nothing is refused at 65: a build spends at most what's left, the change is saved, and cards it couldn't price show **price pending** until the nightly refresh. **Refresh prices** is admin-only (`POST /api/refresh` answers 403); prices refresh nightly for everyone. A CSV upload is a full build but still uses the 24-hour JustTCG cache; add, edit and remove still price new cards only.
- `ADMIN`: no limits.
- Set different values with `REFRESH_DAILY_LIMIT`, `REQUEST_DAILY_LIMIT` (JustTCG requests per user) and `FULL_MAX_JUSTTCG_REQUESTS` (JustTCG requests one refresh may spend, default 30) in the environment when you run `sst deploy`.
- Each user's builds run one at a time, and each build caps its own price-API requests. To also cap builds across all users, set `BUILDER_RESERVED_CONCURRENCY` (for example `2`) when you run `sst deploy`. It's off by default because a new AWS account's Lambda quota (10) leaves no room to reserve any; ask AWS for a higher quota first.
- CSV uploads: up to 4 MB and 5,000 rows, with the same columns as the local app.

### Missing images

**Refresh prices** (and an upload) also looks for images of cards that have none, as part of the same refresh; it doesn't use up another refresh. Each refresh asks the card databases again for up to 60 cards and fetches up to 40 PriceCharting photos, and stops looking after 150 seconds. Found images are saved per user in `users/<sub>/images.json` and reused by every later build, so a card with an image is never looked up again. A source that had nothing is asked again after 3 days; a failed request is retried on the next refresh. A card TCGdex has no picture or TCGplayer id for gets TCGplayer's picture by the id its price came from. The shared lookup cache keeps each file's date between builds, so TCGdex set lists and cards that can still change are asked for again after 3 days and new promos show up. Adding, editing or removing a card only reuses images found earlier. Cards still without an image show a placeholder with their name, set and number. Details: [README, Missing images](../README.md#missing-images).

After a **CSV upload** the builder keeps going past those caps until every image-less card has been checked:

- It runs image-only builds of about 2 minutes of lookups each, with no price requests (cards keep their prices) and no lookup caps. PriceCharting is still asked at most once every 1.5 seconds. Each build saves the page, so new images appear as they're found.
- The page shows "Finding card images… 30 of 52 checked · 21 found" at the bottom and drops new images into the open tab without a reload.
- A card change or **Refresh prices** made meanwhile waits for the current image build (usually a few minutes, at most about 6), then runs before the fill continues.
- Near the 15-minute Lambda timeout the builder starts a new run of itself. One upload gets at most 4 runs (about an hour of builder time, enough for several hundred cards); after that, or if a whole image build finds almost nothing new (a source keeps failing), the fill stops and **Refresh prices** looks for the rest. Failed lookups aren't retried within the same fill.
- The image fill doesn't count against the daily refresh limit; the upload itself counts as one refresh, as before. Progress is kept in the `FILL` item in the table.

### Nightly refresh

`NightlyRefresh` (an `sst.aws.Cron` in `sst.config.ts`) runs `hosted/vb_hosted/nightly.py` at 08:00 UTC: 3 AM EST, 4 AM EDT (EventBridge cron is UTC only).

- It starts the same full build as **Refresh prices** for each `users/<sub>/collection.csv`, through the same per-user build lock, with the same JustTCG pacing and `FULL_MAX_JUSTTCG_REQUESTS` cap. Accounts an admin turned off are skipped. It doesn't count against `USER` daily limits.
- If a build is running (a manual refresh or an image fill), the nightly one is queued after it. Nightly and manual **Refresh prices** always refetch JustTCG prices (they ignore the 24-hour price cache). If a card gets no fresh quote, the last listed JustTCG price is kept (not $0, and not PriceCharting when a previous JustTCG price is on file).
- Nightly builds use the backup JustTCG key first (when one is set up) and fall back to the primary if it is rejected or out of requests, so the primary is saved for in-app use. Usage is still logged per key.
- The snapshot lands in `users/<sub>/history/<UTC date>.json`; a second build the same day replaces it.
- Everyone's builds run at about the same time and share one lookup cache, so each build merges its results into whatever the others saved since it started (`hosted/vb_hosted/lookups.py`): the newest price of each card and the newest copy of each file win. A save that keeps losing to others logs `shared lookups not saved` and doesn't fail the build. The account's own snapshots also record when each price was looked up (`at`), so even then its next add, edit or remove keeps the newer price instead of the cache's older one.
- Every build also prices the account's **Wishlist** (the builder writes the saved Wishlist to `data/wishlist.json` and passes `build.py --wishlist`): each card at Near Mint, its chosen printing or the base one, through the same pricing service after the collection, so the collection gets the requests first. A card JustTCG doesn't price (no key, the cap is spent, no listing) gets TCGdex's market price instead. Only a refresh or a newer JustTCG quote replaces a price the page already shows. The prices go into the page data as `wishlistPrices`; the Wishlist shows them first and looks a card up on TCGdex in the browser only when the last build didn't price it. A friend's shared Wishlist with prices shared carries the owner's nightly prices. A nightly refresh refetches them like the collection's (about 1 more request per 20 Wishlist cards); an add, edit or remove only prices Wishlist cards that were never priced.
- JustTCG on the free plan: one full refresh costs about 1 request per 20 TCGplayer-priced cards (a 255-card collection is 13), so a nightly run is about 400 of the 1,000 monthly requests. The 100-a-day and 10-a-minute limits are shared by every account, so with several large collections the later ones may get "price pending" until the next night.
- Change the time with `NIGHTLY_SCHEDULE="cron(0 9 * * ? *)"`, or leave the job out with `NIGHTLY_SCHEDULE=off`, when you run `sst deploy`.

### JustTCG usage

Every build that sent at least one request writes what it spent (`build.py --usage-file`: requests, cards, and the `_metadata` quota JustTCG sent with its last answer; when a run fails over, the backup key's own requests, cards and quota too). A "request" is one JustTCG HTTP call (up to 20 cards on the free tier). The builder files it under the user and trigger (`manual`, `nightly`, `upload`, `card-change`). The key stays in Secrets Manager and is never stored or sent to the browser.

- `shared/justtcg/quota.json`: the newest quota JustTCG reported for each key (plan, per-minute limit, daily and monthly used / limit / remaining): the primary key's at the top level (so a file from before the backup key reads as the primary's), the backup key's under `backup`. The billing-month meters on the Admin tab (for example 66/1000) are these counters, not a sum of the app's log. A key that answers 429 (out of requests) shows as used up until its next report.
- `shared/justtcg/runs/<YYYY-MM>.json`: one line per build that sent requests, with the primary key's counters after it; when the backup key sent some, its share is under `backup`. One file per UTC month. A 0-request run (a cache-hit nightly, for example) is not logged and does not appear in the table.

The **Admin** tab reads those, so viewing it costs no JustTCG request. It shows a **Primary key** and a **Backup key** panel (the backup says so when none is set up, or when it hasn't been checked yet), each with today and this billing month against the plan, with resets (daily at 00:00 UTC, shown in Eastern; monthly on the JustTCG billing date), and a table per user: today, this month, by trigger, and the last run, plus all users together and the nightly job. The **Users** list below it shows each user's requests today against their 65 (nightly ones left out, so it can be lower than the table's **Today**). **Check now** makes one light call (`GET /v1/games`) per key for a fresh quota, at most once a minute per key, logged as `check`; if one key is rejected or errors, the other is still checked and the error is shown next to the button. Each call is counted as one request in the app's log; JustTCG may not increment its billing-month meter for it.

Reconciling (per key): JustTCG's monthly counter after each logged run should grow by that run's requests; any extra is shown as usage from outside the app (another script using the same key, for example). A drop in the counter marks a new billing period. "Today" compares JustTCG's daily count with what the app logged before that report.

### Friends

The **Friends** tab (hosted only; `web/hosted.js` and `hosted/vb_hosted/friends.py`) shows the binders other people share, read-only and read fresh from their account each time: My Binders, All cards and the Wishlist, each shared on its own, with or without prices.

- **Filters.** An open binder has a search box (name, number, set, printing, grade, type) and **Set**, **Type**, **Rarity** and **Condition** menus. They run in the browser on the cards the API already sent, so they never change the friend's binder or ask for more of it. The matching cards are packed into binder pages of the same size, in the friend's order; **Clear filters** brings back the binder as they laid it out. A menu shows only when it would leave some cards out.
- **What isn't shared can't be filtered by.** The API leaves prices out unless the owner shares them, and Near Mint, Lightly Played and so on come with the prices. Without them, Condition offers only Ungraded and Graded, and the matches show no value.
- A shared **Wishlist** has search and Set only (its cards carry no type, rarity or condition), and stays a card grid.
- Routes: `GET /api/friends/binders`, `GET /api/friends/binders/<owner>/<id>`.

### Trades

The **Trades** tab (hosted only; `web/trades.js` and `hosted/vb_hosted/trades.py`) lets people trade cards. Everyone on the site can trade with everyone else.

- **Building an offer.** Your cards sit beside the other person's shared cards (from their shared My Binders, or All cards if they share it; a **Binder** menu picks which when they share more than one), each as a list. Each side has a **Set** picker (the sets on that side, newest first, with how much of each set you own), a search box and **Sort** (price, set and number, or name). Click cards to put them in **You give** and **You get**; the totals and a verdict update as you go. The verdict is measured against what you give: within 5% either way is *About even* (blue), getting at least 5% more is *In your favor* (green), giving more than 5% more is *In their favor* (red), and the bar under the totals takes the same color. You can offer any of your cards, but only ask for cards the other person shares. Prices always show here, even for binders shared without prices. The magnifier on any card shows it up close.
- **Answering.** The person it was sent to can **Accept**, **Decline**, or **Change it** (send it back with different cards; the old offer is marked changed). Either person can cancel until the cards move. Offers don't expire.
- **Handing over.** After you swap the cards in person, each person taps **I've handed over my cards**. The second tap moves the cards: they come out of one collection CSV (the whole row, or fewer copies in it) and go into the other as new rows, keeping the card, condition, grade and cert. The receiver's copy drops the giver's notes (except the wear, which the pricing step reads from them), has no folder, is dated the day of the trade, and has its cost basis set to its price in the trade. Both binders then rebuild (a "change" build each), and the page updates in place.
- **Safety.** Nothing moves unless every card is still there (found by its row key, or else the same card, grade and wear, in case the CSV was re-uploaded); otherwise the trade says which card is missing and stays accepted. The rows to add are saved on the trade first, then each person's CSV is rewritten on its own (conditional on its ETag, retried a few times) and recorded as done, so a retry (either person can tap **Finish moving the cards**) completes what's left without moving anything twice. A card can be in two open trades; whichever finishes first takes it, and the Trades list warns about it.
- **Storage.** Each trade is kept twice, one copy under each person (`PK USER#<sub>`, `SK TRADE#<id>`), and both copies are written in one DynamoDB transaction conditional on the trade's version, so two taps at once can't both go through. Listing your trades is one `Query`. Each line keeps a snapshot of the card and its price from the day of the offer. API responses never contain user ids: the other person is an opaque owner id and a name.
- **The Trades tab** shows one of three tabs at a time: **Active** (open offers, sent and received; the ones that need you first), **Accepted** (swapping in person, and finished trades) and **Declined** (declined, cancelled, and offers replaced by a changed one). Each trade has a colored pill for its state (new offer, changed offer, offer sent, accepted, handed over, completed, declined, cancelled, countered), and a tab shows a red count when something in it needs you.
- **The red count.** The page asks `GET /api/trades/count` about once a minute while it's open (and when you come back to the tab). It shows how many trades need you on the Trades tab, on **More** on phones, and in the browser tab's title, and a short message when an offer arrives, comes back changed, or the other person hands over. There's no email or push yet.
- A `USER` can send 100 offers and changed offers a day; accepting, declining and handing over don't count.
- Routes: `GET /api/trades`, `GET /api/trades/count`, `GET /api/trades/people`, `GET /api/trades/binders/<owner>/<id>`, `POST /api/trades`, `GET /api/trades/<id>`, `POST /api/trades/<id>/accept|decline|cancel|handed-over`. The API Lambda needs `dynamodb:Query` on the table for this (granted in `sst.config.ts`; the transaction itself needs only `PutItem`).

## One-time setup

You need the AWS CLI, [OpenTofu](https://opentofu.org/) 1.8 or later, Node.js 20 or later, [uv](https://docs.astral.sh/uv/), and the `dlang-sandbox` AWS profile signed in. Everything below uses `us-east-1`.

### 1. Create the state bucket

OpenTofu keeps its state in an S3 bucket you create once:

```bash
ACCOUNT=$(aws sts get-caller-identity --profile dlang-sandbox --query Account --output text)
STATE=virtual-binder-tofu-state-$ACCOUNT
aws s3api create-bucket --bucket "$STATE" --region us-east-1 --profile dlang-sandbox
aws s3api put-public-access-block --bucket "$STATE" --profile dlang-sandbox \
  --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-versioning --bucket "$STATE" --versioning-configuration Status=Enabled --profile dlang-sandbox
```

### 2. Apply the infrastructure

```bash
cd infra
cp backend.hcl.example backend.hcl                 # then put your account id in the bucket name
cp terraform.tfvars.example terraform.tfvars       # then set admin_email to your own address
tofu init -backend-config=backend.hcl
tofu plan -out tfplan
tofu apply tfplan
tofu output name_servers
```

`backend.hcl` and `terraform.tfvars` are gitignored; keep your email and account id in them, not in committed files. If you set `admin_email`, Cognito emails that address a temporary password and the account joins `ADMIN`. The temporary password lasts 7 days.

### 3. Point GoDaddy at Route 53

Do this right after `tofu apply`; the certificate in step 5 can't be issued until the delegation works.

1. Run `tofu output name_servers` in `infra/`. You get four names like `ns-123.awsdns-45.com`. Copy them without any trailing dot.
2. Sign in at [godaddy.com](https://www.godaddy.com/) and open **My Products**.
3. Next to **myvirtualbinder.com**, select **DNS** (or open the domain and choose **Manage DNS**).
4. If **DNSSEC** is turned on for the domain, turn it off first. Route 53 isn't signing this zone, and leaving DNSSEC on at GoDaddy would make the domain stop resolving.
5. Open the **Nameservers** tab and select **Change Nameservers**.
6. Choose **I'll use my own nameservers**.
7. Enter the four Route 53 names, one per box. Select **Add Nameserver** to get a third and fourth box.
8. Select **Save**, then confirm the warning that GoDaddy DNS records stop applying.
9. Check the delegation. It often takes under an hour, but can take up to 48:

   ```bash
   dig NS myvirtualbinder.com +short
   dig NS myvirtualbinder.com @8.8.8.8 +short
   ```

   Both should list the four `awsdns` names.

Records you had at GoDaddy (email forwarding, for example) stop working once the name servers change; recreate any you need in the Route 53 zone. Keep the zone in place afterwards. A new zone gets new name servers, and you'd have to repeat these steps.

### 4. Add the price API keys (optional)

Without keys, cards show PriceCharting prices from each user's export, the same as the local app. To add keys without leaving them in your shell history:

```bash
read -rs KEY && aws secretsmanager put-secret-value --profile dlang-sandbox --region us-east-1 \
  --secret-id virtual-binder/prod/justtcg-api-key --secret-string "$KEY"; unset KEY
# Optional backup JustTCG key (needs the tofu apply that creates the secret, then a redeploy):
read -rs KEY && aws secretsmanager put-secret-value --profile dlang-sandbox --region us-east-1 \
  --secret-id virtual-binder/prod/justtcg-backup-api-key --secret-string "$KEY"; unset KEY
read -rs KEY && aws secretsmanager put-secret-value --profile dlang-sandbox --region us-east-1 \
  --secret-id virtual-binder/prod/pkmnprices-api-key --secret-string "$KEY"; unset KEY
```

### 5. Deploy the site and API

From the repository root. SST refuses to deploy to any account but yours: put your 12-digit account id in `.aws-account-id` at the repository root (gitignored), or set `VB_AWS_ACCOUNT_ID`.

```bash
aws sts get-caller-identity --profile dlang-sandbox --query Account --output text > .aws-account-id
npm ci
uv sync
npx sst deploy --stage prod
```

The stage name has to match the OpenTofu `stage` (default `prod`), because SST reads `/virtual-binder/prod/*` from SSM. Only the `prod` stage gets the domain (and `www.` redirects to it). Other stages deploy to a CloudFront URL, and each needs its own `tofu apply` with that `stage`.

The first deploy issues a certificate and creates a CloudFront distribution, which can take 15 to 30 minutes. Then open `https://myvirtualbinder.com` and sign in with the invite email.

### 6. Invite people

There's no sign-up page. Create each account from the CLI:

```bash
POOL=$(cd infra && tofu output -raw user_pool_id)
EMAIL=friend@example.com
aws cognito-idp admin-create-user --profile dlang-sandbox --region us-east-1 --user-pool-id "$POOL" \
  --username "$EMAIL" --user-attributes Name=email,Value="$EMAIL" Name=email_verified,Value=true \
  --desired-delivery-mediums EMAIL
aws cognito-idp admin-add-user-to-group --profile dlang-sandbox --region us-east-1 --user-pool-id "$POOL" \
  --username "$EMAIL" --group-name USER
```

Use `--group-name ADMIN` for another admin. An account in neither group can sign in but can't use the site. If an invite expires, run the first command again with `--message-action RESEND`. Cognito's built-in email sends at most 50 messages a day, which is plenty for invites.

The **Admin** tab lists everyone with today's uploads/refreshes and JustTCG requests against their limits (admins show **Unlimited**), plus JustTCG usage under the app's one key (see [JustTCG usage](#justtcg-usage)). Use it to revoke or restore someone. Revoking turns the account off and signs it out everywhere; their data stays until you delete it.

## Rolling out changes

- Site or API code: `npx sst deploy --stage prod`.
- Infrastructure: `tofu plan` and `tofu apply` in `infra/`, then `npx sst deploy` if an output changed.
- The table and user pool have deletion protection, the data bucket can't be destroyed while it holds files, and SST keeps its resources on removal in `prod`, so a bad plan or `sst remove` doesn't delete people's data.

## Try it locally without AWS

`hosted/devstack.py` runs the hosted page with a fake sign-in, the real API and the real builder, all in memory:

```bash
VB_USER_POOL_CLIENT_ID=dev VB_COGNITO_ENDPOINT=http://127.0.0.1:8140/cognito/ node web/build.mjs
python3 hosted/devstack.py --port 8140
```

Add `--small-fill` to shrink the image steps (3 PriceCharting photos per refresh, 20-second image builds), so an upload's image fill is easy to watch.

Then open `http://127.0.0.1:8140` and sign in as `admin@example.test` with `Admin-pass-123`, or as `friend@example.test` with the temporary password `Temp-pass-123`. It's for testing only: tokens aren't signed, and everything is forgotten when it stops.

## Costs

At a handful of users this is mostly the Route 53 zone ($0.50 a month), Secrets Manager ($0.40 per secret a month) and a little CloudFront, Lambda and DynamoDB usage. Cognito is free at this size.
