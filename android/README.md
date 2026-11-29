# DUB LAJ Android

Native Android starter project for the shared DUB LAJ web/API product.

- Package: `com.vortexapp.dublaj`
- Billing dependency: Google Play Billing Library 9.1.0
- Free allowance target: 10 minutes per calendar month
- Subscription product IDs:
  - `dub_laj_starter_100_monthly`
  - `dub_laj_pro_500_monthly`
  - `dub_laj_studio_1000_monthly`
- Consumable top-up product IDs:
  - `dub_laj_topup_50`
  - `dub_laj_topup_100`

## Important

This is the initial Android shell and BillingClient catalog connection, not a release-ready payment flow. Purchase launch and minute crediting remain deliberately disabled until the backend has authenticated accounts, durable wallet/ledger storage, Google Play Developer API verification, purchase acknowledgement/consumption, and refund/revocation handling. Never credit minutes from a client-side purchase callback alone.

Create the matching subscription products/base plans and one-time products in Play Console before catalog items can appear. The package name must match the Play Console app registration.
