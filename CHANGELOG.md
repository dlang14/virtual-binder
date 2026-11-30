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
