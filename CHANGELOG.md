# Changelog

## Unreleased

- Add cards: a card name is optional once you pick a set, so you can page through a whole set (by number), as in Set completion. **Sort** adds price, high to low and low to high (it fetches every matching card's price, up to 400 cards; cards with no price go last). A **Rarity** menu narrows results to Common/Uncommon/Rare, Holo Rare, Double Rare, Illustration Rare, Ultra Rare, Special Illustration Rare, Hyper and Secret Rare, Shiny, ACE SPEC or Promo; TCGdex does the filtering. The server now asks TCGdex for a card again after 3 days, so search prices stay current (the build still keeps matched cards for good). `GET /api/catalog/search` takes `rarity` and `sort=price_desc|price_asc`, and no `q` when `setId` is given.
- Card pop-ups (a shared binder's card, a gray missing slot, the Pokédex swap panel) have padding and a **×** close button; on phones the buttons are full-size and the pop-up scrolls. The Pokédex swap panel no longer sits in a box inside the card, so its table fits. Fix: a shared card's price showed an empty "Price" row and "· ·"; it now reads "$79.65 · Near Mint · Holofoil".
- Add cards, redesigned: results are a grid of small tiles (about 12 on a screen instead of 2), newest sets first (**Sort** turns that round), each with TCGdex's market price and an **Own ×N** badge for cards you already have. Picking one opens the Add panel beside the grid (a bottom sheet on phones) with printing, condition and quantity as buttons, notes, and a Wishlist heart; adding bumps the badge at once. **Set** is a picker of real set names, your sets first with how much of each you own. **Hide cards I own** filters the grid. Pokémon TCG Pocket cards are left out of search. Placeholder tiles show while the first search for a name runs, and that search is faster: the server now fetches a page's cards in parallel. Set completion's + dialog uses the same panel. `GET /api/catalog/search` takes `setId` and `sort` (`newest` / `oldest`) and returns each card's `price`.
- Phones: the tabs are a bar along the bottom (Home, Binders, Wishlist, Pokédex, and **More** for Value, Set completion and, hosted, Friends, Account and Admin) instead of a sideways-scrolling strip at the top where Value and Set completion were off-screen; **+ Add cards** is a round button above it. The logo row scrolls away with the page.
- Turn binder pages with a sideways swipe (set binders, the Pokédex, My Binders, Friends' binders) or the ← → keys; a hint under the binder says so. A slow drag, as when moving a card in My Binders, doesn't turn the page.
- Phones: the binder header takes two rows instead of three (search, then Sort and Show missing side by side), so the first page shows without scrolling. The note on how prices work is folded behind **About prices and images** on every screen.
- No more "Reload to see it": after you add, edit or remove a card (or, on the hosted site, upload a CSV or refresh prices), the page loads the rebuilt data in place and redraws the open tab, keeping your binder or Pokédex page. The card page says **Saved.** / **Removed.** once the change shows, and a removed card's page links back to its set (or your binders if that was the set's last card). A text box you're typing in isn't redrawn under you. If the new data can't be loaded, a Reload link is offered as before. The hosted image fill uses the same path (`VB.refreshData` / `VB.setData` in `app.js`).
- Admin: the JustTCG usage text says the backup key is used for nightly refreshes, and still as failover when the primary is out of requests or rejected.
- Hosted: the nightly refresh uses the backup JustTCG key first and falls back to the primary when the backup is missing, rejected or out of requests; all other builds stay primary-first.
- Fix: Wishlist TCGplayer search links for cards with no TCGplayer id (such as EUR-priced Galarian Gallery cards) search the name plus number/total (e.g. Suicune V GG38/GG70) instead of Suicune V GG38, which found nothing.
- Wishlist: built-in, shareable Wishlist binder (separate from owned cards, assumes NM, zero JustTCG requests) with TCGdex market prices (EUR converted to USD via Frankfurter), TCGplayer buy links, and add-to-wishlist controls in Add cards, Set completion, gray unowned slots, and Friends' shared binders.
- Base Set: **Shadowless Holo** and **Shadowless Normal** printings in Add cards, priced in USD from JustTCG's `Base Set (Shadowless)` product (Unlimited printing); a shadowless or 1st Edition row with no saved id now finds that product, and the price check accepts it.
- Pricing: an optional `JUSTTCG_BACKUP_API_KEY` takes over for the rest of a build once `JUSTTCG_API_KEY` is rejected (401/403) or out of daily or monthly requests; hosted reads it from the optional `justtcg-backup-api-key` secret.
- Admin: the JustTCG usage panel shows the primary and backup keys' quotas side by side, and **Check now** checks both (one failing doesn't stop the other). Builds record each key's own quota and requests, so a mid-run failover keeps both; existing `quota.json` files read as the primary. The API Lambda now gets the backup secret too (`sst deploy`).
- Pricing: cards TCGdex has no TCGplayer id for (30th Celebration, some promos) are found by a JustTCG search on the existing key; the id is saved like TCGdex's. PkmnPrices is now only a deprecated last try. New --max-justtcg-searches flag (default 10, counted in the JustTCG request budget).
- Fix: a product with none of the card's printing (Base Set Machamp [Holo] on the 1st Edition-only product) is swapped for the one that has it, via the same search.
- A rejected (401/403) JustTCG or PkmnPrices key is now warned about once per build, and the hosted builder logs it.
- Set completion: a **+** button on every card (click an unowned card too) opens the Add cards form for it in a dialog; after saving, the card un-greys and the counts update at once. Needs the local server or the hosted site (`/api/catalog/card?id=`).
- Value chart (and the card page's price chart): hover, tap or use the arrow keys to see a day's exact value, the change since the day before, and (on the Value tab) the card count.
- Fix: the Value chart cut off the last date label at its right edge ("Dec 10" read as "Dec 1"); the last label now ends at its point.
- Fix: new promos never matched because TCGdex set lists were cached for good. A set list or card that can still change is now asked for again after 3 days, and the cached copy is used when TCGdex doesn't answer (`scripts/freshness.py`). In one collection this matched 12 of 14 unmatched promos.
- Add cards and the image fill show TCGplayer's product image for cards TCGdex has a TCGplayer id but no picture for (most Mega Evolution promos).
- 30th Classic Collection cards show the reprint's own picture from the Pokémon TCG API's `me55c` set (falling back to the original print), which also covers M Gardevoir EX, Rayquaza EX and Solgaleo GX.
- Fix: a few failures from one image source (usually the Pokémon TCG API) no longer stop the other card-database image sources for the rest of the build.
- Fix: Set completion and Add cards show pictures for cards TCGdex has none for but the Pokémon TCG API has (Crown Zenith Galarian Gallery, Trainer Galleries, Shiny Vault, most promo sets), from its image CDN (images.pokemontcg.io), found by set id and number and confirmed before use (/api/catalog/set-images).
- Fix: 30th Classic Collection cards had no picture in Add cards and Set completion; both now show the original print's image, found by the server and cached (`/api/catalog/set-images`).
- Fix: 30th Classic Collection cards added online had no picture and a $0 price. They now go in the 30th Celebration set under their original printed number (`scripts/manage/printed_numbers.json`).
- Fix: a Classic Collection reprint whose number matches a main-set card (Pikachu & Zekrom GX #33) is no longer matched to that card by a weak name match.
- Fix: original-print image lookup finds EX and GX cards (the Pokemon TCG API spells them "Genesect-EX").
- New look: a sidebar (Home, Binders, Pokédex, Value, Set completion, **+ Add cards**) on a light gray page; the Theme menu is gone.
- Home: card, set and value totals, binders to pick up, recently added cards and Pokédex progress by region.
- Binders: each set is a binder (plus All cards, the Pokédex regions and your own binders), shown as two 4×4 pages with a page slider, **Show missing** and search.
- Card page: market price at your condition, change since the last snapshot, edit or remove your copies, its Pokédex slot and binders, and your other cards of that Pokémon.
- Pokédex: a row of region tiles (ring, percent, name, owned / total) and **Find a Pokémon or #**. Value: 1W / 1M / All, most valuable binders, biggest moves and top cards.
- Hosted site: script and stylesheet links carry a content hash, so a deploy is never mixed with cached old files.

- Nightly and manual **Refresh prices** always refetch JustTCG prices (they no longer reuse the 24-hour cache).
- If a refresh gets no fresh quote for a card, the last listed JustTCG price is kept (not $0, and not a PriceCharting fallback when a previous TCGplayer price is on file).
- Fix: a TCGdex cache constant no longer overwrote the 24-hour JustTCG price TTL, which had made nightly refreshes skip refetching for three days.

- Hosted multi-user site for `myvirtualbinder.com` (see `docs/hosting.md`).
- Invite-only sign-in with Cognito; first sign-in sets a new password.
- Upload your own PriceCharting CSV; add, edit and remove cards online.
- Daily limits for `USER` accounts (3 CSV uploads a day, 100 card changes); none for `ADMIN`. **Refresh prices** is admin-only.
- Admin tab to revoke and restore access, with each user's usage today vs. limits.
- My Binders and Pokédex picks saved per account on the hosted site.
- iPhone layout: safe areas, larger touch targets, no sideways scrolling.
- `build.py --no-pc-photos` skips PriceCharting photo fetches.
- Builds look up images again for cards matched without one and remember what they find (`data/cache/images.json`); `--fill-images`, `--max-pc-photos` and `--fill-seconds` bound the work. On the hosted site, Refresh prices does this within the same refresh.
- Cards with no image show a placeholder with their name, set and number.
- Hosted: after a CSV upload, the builder keeps looking until every image-less card is checked (up to 4 builder runs), shows progress, and adds images to the open page as they arrive.
- Pricing checks each TCGplayer match against the export row (name, number, set, variant words such as stamps or 1st Edition, and a price far from the export's). A mismatch keeps the last listed JustTCG price when one is on file, otherwise the export's PriceCharting price, shows an "unverified" chip, and is listed in the build report.
- Hosted: a nightly **Refresh prices** for every account at 08:00 UTC (3 AM EST), through the same build lock and JustTCG caps.
- Hosted: **Refresh prices** is admin-only (the API enforces it); everyone gets the nightly refresh.
- Admin tab: JustTCG usage from JustTCG's own counters (plan, today, billing month, per minute, resets in Eastern), every build that sent requests logged per user and trigger (a 0-request run is not; one request is one HTTP call for up to 20 cards), the nightly job's share, and the difference from JustTCG's count. **Check now** costs one request in the app's log.
- Snapshots keep each card's price with its TCGplayer id, source and verified flag; the card zoom panel shows a 90-day sparkline and the change over 1, 7 and 30 days.
