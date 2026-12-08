# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Knochenwerk (info@knochenwerk.at) is an Austrian single-page static website for a niche medical 3D printing service. The site takes customer CT scan data, 3D-prints anatomical bone replicas in PETG plastic, and ships them within Austria and Germany. Owner: Philipp Koller, Innsbruck.

## Tech Stack

- **Pure static site**: HTML5, CSS3, vanilla JavaScript (ES6+) — no build step, no bundler
- **Hosting**: Cloudflare Workers (serves `homepage/` as static assets)
- **CDN dependencies**: Three.js r128 (3D viewer), Web3Forms (order form submissions), Google Fonts (Fraunces, Geist)
- **3D assets**: STL bone models in `homepage/models/`

## Deployment

```powershell
# Deploy to Cloudflare Workers
wrangler deploy

# Local dev server
wrangler dev
```

Config is in `wrangler.jsonc`. The `homepage/` directory is the assets root — all paths in HTML are relative to it.

## Code Architecture

### Single-file app (`homepage/index.html`)
Everything is in one HTML file. Key inline JavaScript sections:

1. **i18n system** — A large `translations` object with `de`/`en` keys. `applyTranslations()` walks `[data-i18n]` elements and applies strings. Language is persisted in `localStorage`. All user-visible text must be added to both `de` and `en` sections.

2. **3D viewer** — Three.js STLLoader renders bone models on a `<canvas>`. Falls back to procedural geometries if STL files fail to load. Lazy-loaded via `IntersectionObserver`. Controls: drag = rotate, Ctrl+scroll/pinch = zoom.

3. **Contact modal** — A neutral contact form ("Fragen?": email + message, no package, no price, no CT data) opened by `[data-contact]` buttons. Submits via Web3Forms API (`api.web3forms.com`). The Web3Forms access key is embedded in the form HTML. (Until the trade licence is registered there is no order form; see below.)

4. **FAQ accordion** — Simple toggle via event delegation on `.faq-item` elements.

### Bilingual content
All translatable strings use `data-i18n="key"` attributes. When adding new UI text, always add both `de` and `en` entries to the `translations` object at the top of the `<script>` block.

### Posts (`homepage/posts/`)
Standalone HTML files for blog/social posts (post1.html–post7.html). They are independent pages, not part of the main SPA.

### Tools (`tools/`)
`tools/anonymize_dicom.py` strips personal data from a customer's DICOM scan (whitelist of image attributes, fresh UIDs, neutral file names). It is not part of the website and is not deployed. It must be run on the raw scan before any AI-assisted segmentation session reads the data; such sessions work on its output folder only.

### Legal pages
`impressum.html`, `datenschutz.html`, `agb.html` are standalone static pages. They contain legal text specific to Austrian law (GDPR, FAGG §18 custom goods exemption, medical device disclaimers).

## Key Business Constraints

- **No offering until the trade licence (Gewerbe) is registered** — planned for January 2027. Under Austrian law (§ 1 Abs 4 GewO) publicly offering goods or services already counts as practising a trade, so until then the site only informs and offers a neutral contact form: no prices, no order/buy buttons, no delivery times, payment or shipping terms, no `Offer`/`priceRange` in JSON-LD or `llms.txt`, and the AGB stay unlinked (`noindex`). The full pre-pause shop (pricing section, order form with CT consent, AGB link) is preserved at git tag `angebot-vor-gewerbe-pause`; restore it from there when the licence is in place. The CT-data rules and pricing tiers below describe the state after launch.

- **Not a medical device** — copy must never imply diagnostic or therapeutic use.
- **GDPR compliance** — CT data handling must always be described as: encrypted WeTransfer upload (EU servers); personal details (name, date of birth, patient ID, physician, hospital) stripped from the DICOM files before any further processing; 3D model built with an AI assistant (Claude by Anthropic, USA) that only ever sees the stripped image data; all data deleted within 30 days after order completion. The customer gives explicit consent through the required checkbox in the order form (`einwilligung_ct_daten`), which must stay required and must keep naming the AI assistant and the US transfer. Segmentation currently runs on a personal Claude plan: the texts say there is no data processing agreement and that training use is switched off, and must not claim Art. 28 processing or standard contractual clauses until that changes. Do not alter this language without legal review.
- **Pricing tiers** (by complexity, not size): Single bone €59, Several bones (a joint or a section of spine) €79 (both up to approx. 20 cm, including AT/DE shipping), Complex/larger projects price on request.
- **No upfront payment** — payment only after CT data review and order confirmation. This is a deliberate trust-building feature.
