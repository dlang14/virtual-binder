# Virtual Binder

Virtual Binder turns a [PriceCharting](https://www.pricecharting.com/) collection export into a Pokémon card binder you can browse in your browser. It's a small static site: no server, no account. You run one Python script and open `index.html`. Prices at each card's own condition need a free [JustTCG](https://justtcg.com) API key (see [Pricing](#pricing)); without one the site still works and shows the PriceCharting prices from your export.

## Features

- **Home:** your card count, set count and total value, a row of binders to pick up, the cards you added last, and Pokédex progress by region.
- **Binders:** every set you own cards from is a binder, plus **All cards** (the whole collection), the Pokédex regions and your own binders. A set binder shows two 4×4 pages at a time (one on a phone) with a page slider; swipe sideways or use the ← → keys to turn pages. Each pocket shows the card and its price, and **Show missing** fills in the cards you don't own as gray slots (tap one for its TCGdex price). Sort by card number, value or recently added, and search inside the binder.
- **Card page:** click a card for its market price at your condition, the change since the last snapshot, your copies (condition and quantity), its Pokédex slot and binders, and your other cards of that Pokémon.
- **Pokédex:** one 4×4 binder per region, picked from a row of region tiles, from Kanto to Paldea (National Dex #1–1025), in dex order.
  - Each species shows your most valuable card of that Pokémon from any set.
  - Species you don't have appear as grayed-out official artwork.
  - Each tile has a completion ring with the percent, the region name and owned / total. **Find a Pokémon or #** jumps to its slot.
- **Swap the card in a slot:** click a Pokédex slot to see every card you own of that species, then choose **Use this card**. You can also cycle with the ‹ › arrows. Your choices are pinned, saved in the browser, and can be exported or imported as `picks.json`.
- **My Binders:** make your own binders, like "Eeveelutions", "Charizards" or "Fire types". See [My Binders](#my-binders).
- **Value over time:** every build saves a snapshot of your collection's value, so the Value tab can chart it and list your biggest gainers and losers since the last export. PriceCharting doesn't keep that history for you. See [Value over time](#value-over-time).
- **Set Completion:** pick any of TCGdex's English sets to see every card in it in set-number order, which ones you own (with your value) and which you're missing, and what it would cost to finish the set. See [Set Completion](#set-completion).
- **Add cards:** search TCGdex by name, or pick a set to see all its cards (newest sets first or by price, optionally one rarity and a number), pick a card from a grid that shows each one's market price and how many you own, choose its printing, condition and quantity, and save it to your collection file; it is priced and your pages update on their own. You can also edit a card's condition and quantity, or remove it, on its card page. See [Add, edit and remove cards](#add-edit-and-remove-cards).
- **Image fallbacks:** card images come from TCGdex or the Pokémon TCG API. If neither has an image, TCGplayer's product image is used when TCGdex lists the card's TCGplayer id or the card was priced by one, else the PriceCharting product photo, tagged **PC photo**. If that's missing too, the pocket shows a placeholder with the card's name, set and number (Pokédex slots show official artwork). Images that fail to load fall back to the next source automatically. See [Missing images](#missing-images).
- **Prices at each card's own condition:** English cards are priced from TCGplayer market prices (via JustTCG) at the condition in your notes column (no note = Near Mint) and the right printing. A card with no fresh exact price keeps its last listed JustTCG price when one is on file; otherwise it shows a labelled PriceCharting price or "no price", never another condition's. See [Pricing](#pricing).

## Requirements

- Python 3.8 or newer, on macOS, Windows or Linux. The build uses only the standard library, so there's nothing to `pip install`. On Windows, see [Windows](#windows).
- A modern browser. Chrome, Edge or Firefox are recommended; see [Saved picks](#saved-picks) for Safari.
- An internet connection for the first build, which fetches set lists and images. After that, results are cached.
- Optional but recommended: a free [JustTCG](https://justtcg.com) API key for per-condition prices (and a free [PkmnPrices](https://pkmnprices.com) key for a few promos). See [Pricing](#pricing).

## Quick start

```bash
git clone https://github.com/dlang14/virtual-binder.git
cd virtual-binder

# Try it with the made-up example data:
python3 scripts/build.py data/sample-collection.csv
open index.html          # macOS. On Linux: xdg-open index.html
```

On Windows, use the PowerShell commands in [Windows](#windows).

## Use your own collection

1. **Export your collection from PriceCharting.** Sign in, add your cards to your collection, then go to <https://www.pricecharting.com/export-collection> and download the CSV. Free accounts can export once a week.
2. **Put the CSV at `data/collection.csv`.** You can also keep it anywhere and pass its path to the build.
3. **Build:**
   ```bash
   python3 scripts/build.py                        # reads data/collection.csv
   python3 scripts/build.py ~/Downloads/export.csv # or any path
   ```
   The build also saves a value snapshot for the Value tab. It prints a summary: card count, total value, matched and unmatched rows, rows with no species, and rows with no image.
4. **Open `index.html`** in your browser. Reload it after every rebuild.

To add the cards from a new export, replace the CSV and run the build again.

### Windows

Install Python from <https://www.python.org/downloads/> (tick **Add python.exe to PATH**) or from the Microsoft Store. On Windows, the command is usually `py` instead of `python3`; `python` also works if it's on your PATH. Every `python3 scripts/build.py …` command in this README works the same way with `py scripts\build.py …`.

If you don't use git, download the repository with **Code → Download ZIP** on GitHub and extract it.

In PowerShell:

```powershell
cd $HOME\Downloads\virtual-binder
py scripts\build.py data\sample-collection.csv    # try the example data
py scripts\build.py                                # your export, saved as data\collection.csv
py scripts\build.py $HOME\Downloads\export.csv      # or any path
Start-Process index.html                          # open the site in your default browser
```

You can also double-click `index.html` in File Explorer. Chrome, Edge and Firefox all work from a local file. After a rebuild, reload the page; press **Ctrl+Shift+R** to make sure the browser loads the new files. To force a fresh download of everything the build caches, delete the cache folder with `Remove-Item -Recurse -Force data\cache`.

### What the build does

`scripts/build.py` reads the CSV and matches each row to a card in the Pokémon TCG API, with TCGdex as the fallback, using the set name, card number and card name. It writes two files:

- `data/cards.json`: the full matched data
- `binder-data.js`: the same data as a JavaScript global, so the page works when opened straight from a file (`file://`)

API responses are cached in `data/cache/`. A TCGdex set list or card that can still change (a set released in the last year, or one with cards that have no image yet, and a card with no image or TCGplayer id) is asked for again after 3 days, so new promos and late images show up on their own; if TCGdex doesn't answer, the cached copy is used. Delete the folder to refetch everything.

Prices come from the pricing step described under [Pricing](#pricing).

Supported sets are listed in `SET_MAP` at the top of `build.py`. To add a set, add its PriceCharting set name (the `console-name` column) with its Pokémon TCG API and TCGdex set ids. Rows that can't be matched are listed under **Not matched** at the bottom of the page, and their prices still count toward the total.

### How cards map to Pokédex species

Species are found from the card name. The 1,025 species names come from [PokeAPI](https://pokeapi.co/) at build time.

- **Longest names first:** "Mr. Mime" isn't read as "Mime Jr.", "Porygon-Z" isn't read as "Porygon", and "Iron Valiant", "Tapu Koko" and "Chien-Pao" stay whole.
- **Extra words are ignored:** prefixes and suffixes don't change the species. For example, "Team Rocket's Weezing", "Alolan Exeggutor ex", "Mega Charizard X EX", "Radiant Greninja" and "Dialga LV.X" all count as the base species.
- **Tag teams count for each Pokémon:** "Moltres & Zapdos & Articuno GX" fills three slots.
- **Hisui:** the Hisuian Pokémon (#899–905) are shown in the Galar tab with a "Hisui" tag. Meltan and Melmetal are shown in Alola.

### Sets that don't match

The build matches each PriceCharting set name ("console name" in the CSV) to the card databases automatically. It drops the "Pokemon " prefix and compares names while ignoring case, punctuation, accents and "&"/"and"/"vs", so "Pokemon Fire Red & Leaf Green" finds "FireRed & LeafGreen". A matched set also includes the subsets PriceCharting lists under it: Trainer Gallery, Galarian Gallery, Shiny Vault and Classic Collection cards. Japanese sets are looked up in the `JA_SETS` table in `scripts/build.py`, because TCGdex lists them only under their Japanese names.

At the end of the build, a summary lists the sets that were matched automatically and any that weren't. Rows from an unmatched set still build: they keep their PriceCharting price and use PriceCharting's product photo when it has one. Chinese, Korean, Topps and other sets that neither database covers stay unmatched.

To map a set yourself, add a line to `SET_MAP` at the top of `scripts/build.py`. Use the console name exactly as it appears in your CSV, with TCGdex set ids (from `https://api.tcgdex.net/v2/en/sets`) and, optionally, Pokemon TCG API set ids:

```python
"Pokemon Delta Reign": {"dex": ["<tcgdex set id>"]},
"Pokemon Japanese Eevee Heroes": {"dex": ["S6a"], "lang": "ja", "complete": False, "number_only": True},
```

Entries in `SET_MAP` always win over the automatic match.

## Add, edit and remove cards

The page itself is static, but saving needs a small local server (Python standard library only):

```
python3 scripts/serve.py            # then open http://127.0.0.1:8123
```

It listens on this computer only, serves just the site's own `.html`, `.js` and `.css` files (never your CSV or cache), and edits `data/collection.csv` (or `--csv path`).

- **Add cards** tab: search by name, optionally narrowed to one set (the **Set** picker lists your sets first, with how much of each you own, then every other set, newest first) and a number; or pick a set with no name to see every card in it, by number. **Rarity** narrows it to Common/Uncommon/Rare, Holo Rare, Double Rare, Illustration Rare, Ultra Rare, Special Illustration Rare, Hyper and Secret Rare, Shiny, ACE SPEC or Promo (TCGdex filters it). Results are a grid, newest sets first, or from **Sort** oldest first or by price (high to low or low to high; cards with no price last). Sorting by price needs every matching card's price, so it works on up to 400 cards (pick a set or a rarity to narrow a bigger search) and takes a few seconds the first time; Pokémon TCG Pocket cards, which are digital only, are left out. Results come 24 at a time (**Show more** adds 24 more). Each tile shows the picture, set, number, TCGdex's market price (a Cardmarket euro price shows as about that many dollars, at the Wishlist's exchange rate) an **Own ×N** badge for cards you already have, a heart in its top right corner that puts the card on your Wishlist (or takes it off) without opening it, as on Set completion, a **+** beside its name that puts one Near Mint copy on your list without opening it (in the card's ordinary printing: Normal, or Holo if there's no Normal), and a magnifier in its top left corner that shows the card up close with its details (the same magnifier is on cards in Set completion, the Wishlist, the Add panel and trades); **Hide cards I own** leaves owned cards out (cards you just added with **+** stay until the next search, so nothing moves while you tap). The first search for a name takes a few seconds while the server fetches the cards (placeholder tiles show meanwhile); after that it comes from the cache. When TCGdex has no picture, a Classic Collection reprint shows its own (or its original print's) and a card with a TCGplayer id shows TCGplayer's product image; otherwise it says "No image". Pick a card to open the Add panel (a sheet from the bottom on a phone): choose a printing, a condition (NM, LP, MP, HP, DMG), a quantity and optional notes, then **Add N to collection**. To add a run of Near Mint cards, tap **+** on one after another; tapping the same one again adds another copy. Either way the card goes on **your list**, above the results, and the list is saved together: by itself at 20 cards, on **Save N now**, when you leave the tab, or when the app next opens if you closed the page. The count and **Save N now** stay at the top of the screen while you scroll. × takes a card off it. The tile shows **On list ×N** until then, and **Own ×N** once it's saved. The list lives in this browser; a card that can't be added stays on it with the reason. If the connection drops during a save, those cards are marked **Not sure it saved** and wait for you to choose **Save again** or **Take off the list**, so nothing is added twice behind your back. The heart adds the card to your Wishlist instead.
- **Edit or remove:** open a card from any binder. **Your copy** has a row per owned stack with the condition, quantity, **Save** and **Remove**.
- **Starting from nothing:** a fresh clone needs no `data/collection.csv` and no built page. `serve.py` builds an empty page on first start, and your first add creates `data/collection.csv` (and `data/`). If you already have a CSV, the first start builds the page from it (a normal full build).
- **Printing:** the menu offers the printings TCGdex lists for that card that pricing can tell apart: Normal, Holo, Reverse Holo, and their 1st Edition versions; Base Set also offers **Shadowless Holo** / **Shadowless Normal** (written as the `[Shadowless]` tag). The choice is written as the `[Reverse Holo]`-style tag in the product name, which is where the pricing step already reads a card's printing, so it is priced from the matching JustTCG printing (a Reverse Holo is never priced as the Normal card). Normal has no tag, as in a PriceCharting export, unless the card also has a Holo. Not offered, because the price sources can't identify them: stamped promos, jumbo cards, and other special products such as red-cheek Pikachu. When TCGdex lists several 1st Edition products, the first is used.
- **What gets written:** a new row in the PriceCharting export format (id `tcgdex:<card id>:<printing>`, `Name [Tag] #Number`, the set's name, quantity, today's date). The condition goes in the notes column the way pricing reads it: `LP`, or `LP - corner whitening` with your own text after it. A note that names a different wear level is refused, because the price would be ambiguous. Changing a quantity scales the row's PriceCharting price and cost basis so per-card amounts stay the same.
- **Price on add:** every saved list, edit and remove rebuilds `binder-data.js` in the background (`build.py --price-new-only`), so the page needs no manual build. Only never-priced cards are looked up: a list of up to 20 new cards costs one JustTCG request (the same card in two conditions needs a second); cards priced in the last 24 hours cost none. The rest of your collection isn't refetched by an add, however old its prices are, and an edit never replaces a price with an older one. A hosted nightly or manual **Refresh prices** (or a local `build.py --refresh-prices`) refetches those. Each add-triggered build is capped at 3 JustTCG requests, at most 2 of them searches for cards TCGdex has no TCGplayer id for, so the free tier (100 a day, 1,000 a month) is never burned by adding cards. Changes that arrive during a build fold into one more build. The banner on the Add cards tab follows it, then loads the rebuilt `binder-data.js` into the open page and says **Your pages are up to date**: the card page, binders, Home and Value show the change without a reload, and you stay on the page you were on. If that load fails, the banner offers **Reload to see them** instead. A separate "Rebuild now" button isn't needed.
- **Price pending:** if JustTCG can't answer (daily or monthly limit, rate limit, outage) and the card has no previous JustTCG price, it is saved and shows a **price pending** chip instead of "no price". Nothing is cached for it, so the next add, edit, remove or `python3 scripts/build.py` asks again and the chip goes away once a price comes back. A rejected API key is not "pending"; it shows as no price with the reason. On a refresh, a previous JustTCG price is kept and labelled **last listed**. A brand-new add has no PriceCharting price and nothing to fall back on while a price is pending.
- **Set names:** a card from a set the collection already has uses that spelling. Where PriceCharting spells a set differently from TCGdex (for example "Scarlet & Violet 151" versus TCGdex's "151"), `scripts/manage/set_aliases.json` maps the TCGdex set name to the one your collection uses, so new cards join the existing set group instead of forming a new one. It's seeded with 151, Pokémon GO and the promo sets (which `build.py` groups as "Promo"); add a line when you see a duplicate set. Case, accents and punctuation don't matter, and the right-hand name must be one `build.py` can resolve (its `SET_MAP`, or the TCGdex set's own name). A set that isn't listed is written as `Pokemon <TCGdex set name>`. The 30th Classic Collection is aliased to 30th Celebration (the alias to itself keeps that set searchable by its own name), and `scripts/manage/printed_numbers.json` gives each Classic card the number it was originally printed with (Genesect EX is #11, not TCGdex's 4), because PriceCharting, TCGplayer and the original-print image lookup all use that number. Add a line there when TCGdex lists another classic reprint set.
- Every change first copies the old file to `data/collection.prev.csv`, one step of undo.

## Look

One look: a gray page with a sidebar (Home, Binders, Wishlist, Pokédex, Value, Set completion and **+ Add cards**), white panels, and binders in color. On a phone the sidebar becomes a bar along the bottom (Home, Binders, Wishlist, Pokédex and **More** for the rest) with a round **+** for Add cards. Set binders take their color in set order; Pokédex regions have fixed colors. The earlier Theme menu was removed. Card images are never recolored.

## My Binders

Your own binders are listed first on the **Binders** page; **+ New binder** or a preset makes one.

- **Create, rename and delete** binders from the Binders page and the binder's header. Start empty, or start from a preset: Eeveelutions, Charizards, Pikachus, Kanto starters, or Fire types.
- **Page layout:** choose 3×3 or 4×4 per binder. Switching keeps the cards in order and re-flows them onto the new page size. **Add page** adds an empty page; each page has a **delete page** link. **Close gaps** moves cards up to fill empty pockets.
- **Card tray:** the panel on the right lists every card you own (one per CSV row). Filter it by name, set and Pokémon type, sort it, and hide the cards that are already in the binder. Switch the tray to **Unowned species** to place grayed-out artwork for Pokémon you don't have yet.
- **Placing cards:**
  - Drag a card from the tray into a pocket. Dropping on a filled pocket replaces it.
  - Drag a pocket onto another pocket to move it there; if that pocket is filled, the two swap.
  - Drag a pocket out of the pages (for example back onto the tray) to remove it, or use its **×** button.
  - No drag and drop (touch screens, some trackpads)? Click a card, then click a pocket. Click a filled pocket, then another pocket, to move it.
  - Double-click a card in a binder to zoom in.
- **Quick fill** adds every matching card to the empty pockets, adding pages as needed, and skips cards already in the binder:
  - **Species in a list:** for example `Eevee, Vaporeon, Jolteon, Flareon, Espeon, Umbreon, Leafeon, Glaceon, Sylveon`. Names or National Dex numbers work. Options: one card per species (your most valuable), and grayed placeholders for species you don't own.
  - **Name contains:** for example `Charizard`.
  - **Pokémon type:** for example Fire. Types come from TCGdex (see below). If no card has a type, the option is hidden.
- **Empty pockets** are fine and stay where you leave them. A pocket whose card is no longer in your export says so instead of disappearing.
- **Saving:** binders save in the browser's `localStorage`, using the same stable row keys as Pokédex picks, so they survive rebuilds and new exports. If a row's details change in a new export, the pocket falls back to the same PriceCharting product.
- **Export / Import:** **Export binders** downloads `binders.json`; **Import** loads one back and adds its binders (a binder with the same id is replaced). Save an exported file as `data/binders.json` and rebuild to make those binders the default in every browser. A browser that already has its own binders keeps them.

### Pokémon types

The build looks up each owned English card on TCGdex once (about one request per card, cached in `data/cache/dexcard_*.json`) to get its Pokémon type and whether it's a Trainer or Energy card. A first build of a few hundred cards takes about 30 seconds more. Japanese prints and rows that aren't in TCGdex have no type. Run `python3 scripts/build.py --no-types` to skip the lookups.

### Missing images

Some cards have no image in the card databases when they're matched: new promos TCGdex hasn't added art for yet, or a lookup that failed because an API was down. For those rows each build asks again: TCGdex for the card itself; for 30th Celebration classic reprints, the reprint's own picture from the Pokémon TCG API's Classic Collection set (`me55c`), else the original print's; TCGplayer's product image, by the TCGplayer id TCGdex lists for the card (new promos often get an id weeks before an image), or else the id its price came from, if pricing confirmed that product is this card (the image is checked before it's used); the Pokémon TCG API within the row's own sets (by number and name, so another set's card is never borrowed); and then PriceCharting's photo.

- Found images are saved in `data/cache/images.json` and reused; a card with an image is never looked up again.
- A source that had nothing is asked again after 3 days. A request that failed is retried on the next build. A source that fails 3 times is left alone for the rest of the build; the others are still asked.
- `--fill-images N` caps the card-database retries per build (default 40; `0` uses only images found earlier). `--max-pc-photos N` caps PriceCharting photo fetches (default: no limit). `--fill-seconds S` stops looking after S seconds (default: no limit). Whatever is left waits for the next build. `--no-pc-photos` never fetches PriceCharting photos. `--skip-failed-for S` doesn't retry a lookup that failed less than S seconds ago (the hosted upload fill uses this).

## Value over time

Each build saves a snapshot to `data/history/<csv name>/<date>.json`, for example `data/history/collection/2026-11-03.json`. A snapshot holds the date, total value, card and row counts, and each row's per-card price and value, keyed by the same stable row key as picks and binders. A snapshot also records whether its prices were TCGplayer per condition or PriceCharting; when that changes between two snapshots, the Value tab says so, because the gainers and losers then mostly reflect the switch.

- **One per day:** rebuilding on the same day replaces that day's snapshot, so the history has one point per day you rebuilt (in practice, one per export).
- **Kept per CSV name:** building the sample (`sample-collection.csv`) never mixes with your own `collection.csv` history.
- **The Value tab** shows:
  - a line chart of total value over time, and one of card count (inline SVG, no libraries or CDNs)
  - the change since the previous snapshot, and since the first one
  - the top 10 gainers and top 10 losers by per-card price since the previous snapshot, in $ and %
  - cards that are new since the previous snapshot and cards that were removed
  - a table of every snapshot
- **Matching rows between snapshots:** rows pair up by row key. A row whose details changed in the new export (for example a different folder) is paired by PriceCharting id and grade, so it doesn't show up as removed and new.
- **Only one snapshot yet?** The tab says so. Rebuild after your next export to see changes.
- **Options:** `--snapshot-date 2026-10-01` files a build under another date (useful for an older export you still have). `--no-history` skips saving a snapshot.

Prices are only ever the ones each build got from its sources (see [Pricing](#pricing)); nothing is estimated between snapshots.

### Price history per card

Each snapshot item also keeps a card key (PriceCharting id, grade and wear), the TCGplayer id and printing, the price source and whether the match was verified. The build sends the last 90 days of each card's price to the page; the card page shows a price chart, the range, and the change over 1, 7 and 30 days once there are two or more days. Rows still pair up when a folder or quantity changes, because the card key doesn't include them. Snapshots from before this change have no card key and aren't in the per-card history.

## Set Completion

The Set Completion tab has a search box covering every English set on [TCGdex](https://tcgdex.dev), with the sets you own listed first. For the set you pick, it shows:

- how many of its cards you own, and the value of those cards
- every card in the set, in set-number order. Cards you own have a solid highlighted border and a caption like "You own 3 - $1.77": the number of copies and your value for all of them, priced at each copy's own condition like the rest of the binder. Cards you're missing have a dashed border, dimmed art and their TCGplayer market price (or the Cardmarket price in EUR when TCGplayer has none)
- the cost to complete, which is the sum of the USD prices of the missing cards
- links to each card on TCGplayer and PriceCharting

Use the **All / Owned / Missing** buttons to show the whole set, just the cards you own, or just the ones you don't. The tab remembers the last set you opened and your filter choice.

By default, the page fetches set lists and prices from TCGdex's public API when you open a set. This works from `file://`. Results are cached in your browser for 3 days, and **Refresh prices** fetches them again. A large set takes a few seconds to load the first time.

To bake sets into the page so they open instantly and work offline, precompute them at build time:

```sh
python3 scripts/build.py --sets owned          # every set you own at least one card from
python3 scripts/build.py --sets sv03.5,base1   # specific TCGdex set ids
python3 scripts/build.py --sets none           # go back to fetching in the browser
```

The build remembers your choice in `data/cache/completion_sets.json`, so later builds reuse it. Precomputed prices are refreshed when they're more than 3 days old.

Limitations:

- A card counts as owned only when the build matched it to a TCGdex card. Cards matched only through the Pokémon TCG API, and Japanese cards, aren't counted.
- Prices are TCGdex's copies of TCGplayer and Cardmarket prices, not PriceCharting's. Cards with only a EUR price, or no price, are left out of the cost to complete. Very new sets often have no prices yet.
- Precomputing all ~220 sets (about 24,000 cards) would take a long time, so the build only precomputes the sets you ask for.

## Pricing

Each English card is priced at **its own condition and printing**, not with one blended number.

**Condition.** The `notes` column of your PriceCharting export is read for wear: `LP`, `MP`, `HP`, `DMG`, `NM` or the long names (`Lightly Played`, `moderate play`, ...). No note means Near Mint. A note with no wear word (say, "bought at a show") is treated as Near Mint and listed in the build report. A note naming two levels ("LP/MP") gets no TCGplayer price rather than a guess. `SP` (slightly played) counts as LP, which is what TCGplayer calls it.

**Printing.** Rows with no `[tag]` in the product name get the card's base printing (Normal, Holofoil, or Unlimited Holofoil on vintage cards, never 1st Edition). `[Holo]`, `[Reverse Holo]`, `[Shadowless]` and `[1st Edition]` pick that printing. JustTCG keeps Base Set's Shadowless cards in their own set ("Base Set (Shadowless)") with their own product ids; each such product has an Unlimited and a 1st Edition printing, so `[Shadowless]` is the Unlimited printing and `[1st Edition]` the 1st Edition one, both on that product. A Shadowless card counts toward Base Set in Set completion like any other printing. Any other tag (`[Jumbo]`, `[Knockout Collection]`, `[Cosmos Holo]`, ...) is a different TCGplayer product that the price sources can't be trusted to tell apart, so those cards get no TCGplayer price unless you pin them (below). If a card's printing is still ambiguous, it gets no price and the report says why.

**Where prices come from.**

1. [TCGdex](https://tcgdex.dev/) supplies each card's TCGplayer product id.
2. A [JustTCG](https://justtcg.com) name + number search is the rescue for cards TCGdex has no id for (many promos and 30th Celebration cards). It uses the same key, is used once per card (the answer is cached for a week), and the id is remembered in the id registry. The same search swaps a product that has none of the card's printing (say, a 1st Edition-only product for an Unlimited Holo row) for one that has it, unless you pinned the id by hand.
3. [JustTCG](https://justtcg.com) gives the TCGplayer market price at each condition, by product id, in batches of 20 cards per request.
4. [PkmnPrices](https://pkmnprices.com) is deprecated: only tried, when its key is set, for a card neither TCGdex nor JustTCG has an id for.

A rejected (401/403) key is reported once per build on stderr as "pricing warning: ..." (the hosted builder copies it to its log).

**Request limits.** JustTCG's free plan allows 10 requests a minute, 100 a day and 1,000 a month. A build sends at most 9 a minute (or, once JustTCG reports your plan, its per-minute limit less one), so a long first build just takes a few minutes. A per-minute 429 waits for `Retry-After` (or a minute) and tries again, up to 3 times. A daily or monthly 429 is never retried: the rest of the build is skipped, the message says which limit was hit, and the affected cards show "price pending" until a later build. PkmnPrices (60 a minute) is held to 55 a minute, and its daily credit limit isn't retried either.

**What a price can be.** Each row ends up in one of five states, shown on the card and on its card page:

| State | Meaning |
| --- | --- |
| priced | JustTCG / TCGplayer market price, USD, at the card's condition and printing |
| last listed | no fresh JustTCG quote this build, so the last listed JustTCG / TCGplayer price is kept. Prefer this over PriceCharting or $0 when a previous JustTCG price is on file |
| PC price | no exact TCGplayer price (and no last listed JustTCG price), so PriceCharting's price from your CSV (row total ÷ quantity) is shown with a **PC price** label. It isn't adjusted for condition |
| PC price (non-English) | Japanese, Chinese and other non-English cards aren't priced from TCGplayer; they show PriceCharting's price with the same label |
| no price | no TCGplayer price, no last listed JustTCG price, and no PriceCharting price |

PriceCharting stays only as that labelled last resort: its price is for an ungraded card of unspecified wear, so it can't stand in for a condition-specific price without saying so. The header splits the total ("N rows priced per condition · M on PriceCharting ($X)"), and `data/cards.json` keeps each row's original PriceCharting price (`pcUnitCents`) next to the new one. Nothing is ever converted from another currency, and a missing LP price never becomes the NM price.

**Keys.** Put them in a `.env` file in the project folder (git ignores it) or in environment variables:

```
JUSTTCG_API_KEY=...
JUSTTCG_BACKUP_API_KEY=...   # optional
PKMNPRICES_API_KEY=...
```

`.env.example` shows the format. Without `JUSTTCG_API_KEY` the build runs normally and every card keeps its labelled PriceCharting price. `JUSTTCG_BACKUP_API_KEY` is optional: once `JUSTTCG_API_KEY` is rejected (401/403) or out of daily or monthly requests, the build warns once and uses the backup for the rest of that run. Keys are only ever sent in a request header, and never printed or saved.

**Limits and caching.**

- JustTCG's free tier allows 100 requests a day and 1,000 a month. A full refresh of about 250 cards is roughly 13 requests. The build stops after `--max-justtcg-requests` (default 30); at most `--max-justtcg-searches` (default 10) of those are card searches.
- PkmnPrices (deprecated) allows 500 credits a day; each card is searched at most once (`--max-pkmnprices-requests`, default 100).
- Prices are cached for 24 hours in `data/cache/justtcg_prices.json`, so a second ordinary build the same day (including a hosted CSV upload) makes no price requests. `--refresh-prices` (the hosted nightly and manual refresh) ignores that cache and refetches every card; if a card gets no fresh quote, the last listed JustTCG price is kept. `--price-new-only` (add, edit and remove) uses the cache whatever its age, and only looks up cards with no price yet and cards that are new to your collection (or to that condition) whose cached price is over 24 hours old. The resolved TCGplayer id for each card is saved in `data/tcgplayer_ids.json`, so later builds make no id lookups at all.
- `--price-cache-only` prices from the cache and makes no price requests; `--pricecharting-only` skips the price APIs entirely.

**Coverage report.** Every build prints how many rows were priced, how many are missing and why, which were skipped as non-English, any notes that were assumed, and how many API calls it made.

**Pinning a card by hand.** To price a card the build can't (or to fix a wrong id), add it to `data/tcgplayer_ids.json`. The key is `pc:` plus the row's PriceCharting `id` from the CSV:

```json
{"cards": {"pc:1234567": {"id": "654321", "source": "manual", "printing": "Holofoil"}}}
```

`id` is the TCGplayer product id (the number at the end of the card's TCGplayer URL). `printing` is optional and must be one of `Normal`, `Holofoil`, `Reverse Holofoil`, `Unlimited`, `Unlimited Holofoil`, `1st Edition`, `1st Edition Holofoil`; it replaces the `[tag]` rule. Manual entries are never overwritten. Delete a card's entry from `misses` in that file to retry a failed lookup before the 7 days are up.

**Search and pricing code.** The Add cards tab searches [TCGdex](https://tcgdex.dev/) through the local server (`scripts/serve.py`) or, on the hosted site, `GET /api/catalog/search`. That path does not call JustTCG: the price on a result is TCGdex's market price from the card it already fetches, and your own price is fetched later by the change build. TCGdex has no pictures for the Classic Collection reprints, so a result without one shows its original print's (`manage/originals.py`, by the numbers in `printed_numbers.json`), and Set completion asks `GET /api/catalog/set-images?set=<id>` for the same; the server asks the Pokémon TCG API and caches the answers, which the page can't do per card. The pricing code lives in `scripts/pricing/` and knows nothing about the CSV:

- `catalog.py`: `CardCatalog.search(name, set_name, number)` returns candidate cards with TCGplayer ids; `find_tcgplayer_id(CardRef)` resolves one card.
- `service.py`: `PricingService.price_many([PriceItem(card, condition, printing_want)])` returns a `PriceResult` for each (price, source, condition, printing, as-of date, or the reason there's none).
- `domain.py`: `Condition`, `Printing`, `parse_condition`, `parse_variant_tag`, `select_printing` and `PriceResult`.
- `collection.py` is the only part that touches CSV rows, and `scripts/build.py` wires it all together.

## Hosted version

`myvirtualbinder.com` is the hosted, invite-only app (SST stage `prod`, OpenTofu infra, Cognito `ADMIN` / `USER`, no public sign-up). Each person has their own collection: sign in, upload a PriceCharting CSV from the **Account** tab, and add or edit cards as usual. My Binders, Pokédex picks and value history are saved on the account. Search is TCGdex through the API; the JustTCG key stays on the server. Design: [docs/design/aws-multi-user.md](docs/design/aws-multi-user.md). Setup, DNS, inviting people and limits: [docs/hosting.md](docs/hosting.md).

Every night at 08:00 UTC (3 AM ET) an SST Cron runs **Refresh prices** for every account with a collection, so the per-card price history gets one point a day. Nightly and manual refreshes always refetch JustTCG prices (they ignore the 24-hour cache). If a card gets no fresh quote, the last listed JustTCG price is kept. A CSV upload still uses the cache. Add, edit and remove still use `--price-new-only`. Every build also prices your **Wishlist** at Near Mint, after the collection and under the same JustTCG cap (`build.py --wishlist`), so its prices are the same TCGplayer prices as your binder and refresh nightly; a card with no TCGplayer price gets TCGdex's market price, and one added since the last build shows TCGdex's market price until the next. Details: [docs/hosting.md, Nightly refresh](docs/hosting.md#nightly-refresh).

**Friends**: open the binders, All cards and Wishlists other people share with you, read-only. Search a shared binder or filter it by set, type, rarity and condition; the matching cards stay in binder pages. Details: [docs/hosting.md, Friends](docs/hosting.md#friends).

**Trades**: list your cards next to a friend's shared cards (each side filtered by set, with your completion of it), pick cards for each side with their prices and totals in view, and send an offer. They accept, decline or send it back changed; after you swap the cards in person, you each tap **I've handed over my cards** and the cards move between your collections. A red count on the Trades tab shows what needs you. Details: [docs/hosting.md, Trades](docs/hosting.md#trades).

**Refresh prices** is for admins only; everyone else gets the nightly refresh. The **Admin** tab shows JustTCG usage under the app's one key: JustTCG's own daily and monthly counters (as last reported), and every request the app logged per user and trigger (one HTTP call per batch of up to 20 cards; a 0-request run is not logged). Details: [docs/hosting.md, JustTCG usage](docs/hosting.md#justtcg-usage).

## Tests

```bash
python3 -m unittest discover -s tests -v
npm run typecheck                                  # sst.config.ts
(cd infra && tofu fmt -check -recursive && tofu init -backend=false && tofu validate)
```

The tests use made-up cards and make no network requests.

## Troubleshooting

- **`CERTIFICATE_VERIFY_FAILED`** during a build: Python can't verify HTTPS certificates. On macOS with Python from python.org, run **Install Certificates.command** in your `Applications/Python 3.x` folder. On Windows, Python uses the Windows certificate store, so this usually means the network intercepts HTTPS (some work or school networks do); build from another network.
- **"keeps failing; skipping it for the rest of this build"**: the Pokémon TCG API or TCGdex is down or rate-limiting you. The build carries on with the other source, and failed lookups aren't cached, so the next build tries again.
- **Odd characters in the build output** (such as `\u30df`) on a Windows console: that's a Japanese card name the console can't display. It doesn't affect the site. Run `$env:PYTHONUTF8=1` in PowerShell first to see the real characters.
- **Cards show "PC price", "last listed" or "no price":** the card's `[tag]`, condition or id couldn't be priced exactly, or a refresh kept the previous JustTCG price; hover the label or open the card to see why, and see the build's coverage report. A missing key or an exhausted JustTCG quota shows up there too.
- **The page looks out of date:** reload with **Ctrl+Shift+R** (Windows and Linux) or **Cmd+Shift+R** (macOS).

## Direct links

`index.html#pokedex` opens Kanto. `#pokedex-johto`, `#pokedex-hoenn` and so on through `#pokedex-paldea` open the other regions. `#binders` opens My Binders, `#value` opens Value and `#set-completion` opens Set Completion.

## Keep your data private

The files the build generates contain your collection and PriceCharting's prices:

- `binder-data.js`
- `data/cards.json`
- `data/picks.json`
- `data/binders.json`
- `data/history/`
- `data/cache/pc_*.json` and `data/cache/images.json`
- `data/tcgplayer_ids.json` and `.env` (your API keys)

PriceCharting's data is licensed for personal use, so **don't publish your generated files or your CSV**. The included `.gitignore` already excludes them, along with every `*.csv` except the sample. To share your binder, share screenshots instead.

## Project layout

```
index.html          the page
app.js              set binders, Pokédex, picks, image fallbacks, open-binder pages, routes (#home, #binder/<set>, #card/<key>, ...)
home.js             Home and the Binders list
card.js             card page
binders.js          your own binders (drag-and-drop editor)
value.js            Value tab (value over time)
completion.js       Set Completion tab
styles.css          base component styles
ui.css              the sidebar look; re-colors the components in styles.css
scripts/build.py    CSV -> binder-data.js (Python standard library only)
scripts/imagefill.py  images for cards matched without one, remembered in data/cache/images.json
scripts/freshness.py  how long cached TCGdex set lists and cards are trusted before they're asked for again
scripts/serve.py    local server: the page, the add / edit / remove API, and the rebuild after each change
scripts/manage/     collection CSV store, the search / add / edit / remove service (no HTTP; an API can wrap it later), set_aliases.json, background rebuild
add.js              Add cards tab and the card page's save / remove calls
scripts/pricing/    per-condition pricing: card catalog, pricing service, JustTCG client (see Pricing)
tests/              unit tests (python3 -m unittest discover -s tests)
data/sample-collection.csv   made-up example rows to try the site
hosted/vb_hosted/    hosted API and page builder (AWS Lambda)
hosted/devstack.py  local preview of the hosted site with a fake sign-in
web/                hosted page build: sign-in, Trades (trades.js), Friends, Account and Admin tabs, iPhone layout
infra/              OpenTofu: DNS zone, Cognito, DynamoDB, S3, secrets
sst.config.ts       SST: API, builder Lambda, CloudFront site and domain
```

## Data sources and credits

- [TCGdex](https://tcgdex.dev/): card data and images
- [Pokémon TCG API](https://pokemontcg.io/): card data and images
- [PokeAPI](https://pokeapi.co/): species names and official artwork, via the [PokeAPI sprites](https://github.com/PokeAPI/sprites) repo
- [JustTCG](https://justtcg.com) and [PkmnPrices](https://pkmnprices.com): per-condition TCGplayer prices and product ids. Free API keys, optional.
- [PriceCharting](https://www.pricecharting.com/): your collection export, prices, and product photos for cards the card databases don't have an image of. Photos are fetched politely, at most one request every 1.5 seconds, and cached.

## Disclaimer

This is an unofficial fan project. It isn't affiliated with, endorsed by, or sponsored by Nintendo, The Pokémon Company, Game Freak, Creatures, or PriceCharting. Pokémon and all related names and images are trademarks of their respective owners. Card images and data belong to their respective owners and are loaded from the sources above. They aren't redistributed in this repo.

## License

[MIT](LICENSE)
