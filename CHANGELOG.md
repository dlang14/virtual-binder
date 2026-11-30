# Changelog

## Unreleased

- Hosted multi-user site for `myvirtualbinder.com` (see `docs/hosting.md`).
- Invite-only sign-in with Cognito; first sign-in sets a new password.
- Upload your own PriceCharting CSV; add, edit and remove cards online.
- Daily limits for `USER` accounts (3 price refreshes, 100 card changes); none for `ADMIN`.
- Admin tab to revoke and restore access, with each user's usage today vs. limits.
- My Binders and Pokédex picks saved per account on the hosted site.
- iPhone layout: safe areas, larger touch targets, no sideways scrolling.
- `build.py --no-pc-photos` skips PriceCharting photo fetches.
- Builds look up images again for cards matched without one and remember what they find (`data/cache/images.json`); `--fill-images`, `--max-pc-photos` and `--fill-seconds` bound the work. On the hosted site, Refresh prices does this within the same refresh.
- Cards with no image show a placeholder with their name, set and number.
- Hosted: after a CSV upload, the builder keeps looking until every image-less card is checked (up to 4 builder runs), shows progress, and adds images to the open page as they arrive.
- Pricing checks each TCGplayer match against the export row (name, number, set, variant words such as stamps or 1st Edition, and a price far from the export's). A mismatch keeps the export's PriceCharting price, shows an "unverified" chip, and is listed in the build report.
