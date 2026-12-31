# Third-party UI source

The frontend includes styles, Tailwind design tokens, and SVG icon paths derived
from [Wei-Shaw/sub2api](https://github.com/Wei-Shaw/sub2api), reviewed at commit
`15871f904056f548dd874a1d069ffc6cdf777b78`.

Upstream files: `frontend/src/style.css`, `frontend/tailwind.config.js`, and
`frontend/src/components/icons/Icon.vue`. These components are licensed under
GNU LGPL version 3 or later; see [the retained license](LICENSES/sub2api-LGPL-3.0.txt).
The LGPL incorporates the GPL version 3; its text is retained alongside it.
Upstream attribution and original source are retained in `ui/` and in the copied
icon module. `helper/static/native.js` also reuses native control classes and a
small subset of these SVG paths. Helper-specific layout adapters do not include sub2api's outer app
header or sidebar. Rebuild instructions and dependency lockfile are in `ui/`.

The console tabs in `ui/adapters.css`, `helper/static/index.html` and `helper/static/app.js` adapt [SettingsView.vue, sub2api v0.2.33](https://github.com/Wei-Shaw/sub2api/blob/efc24fdc0bc22376cb0c5652960c4637269155b9/frontend/src/views/admin/SettingsView.vue) ([LGPL-3.0-or-later](LICENSES/sub2api-LGPL-3.0.txt)) for hash links and a configurable accent.

The generated stylesheet is included in the Docker image with the corresponding
upstream style source, adapters, build configuration, and license notices so it
can be regenerated or replaced. Other third-party packages retain their own
licenses in their installed distributions.

## Model fingerprint CLI

The image includes [Dubias / lmfpd 0.0.1798611342410](https://www.npmjs.com/package/lmfpd/v/0.0.1798611342410) (MIT, copyright 2026 xqy2006), including its bundled reference data. The unmodified package license is in `/app/fpd/node_modules/lmfpd/LICENSE` in the image. The CLI and its dependencies are locked in `fpd/package-lock.json`. In addition to the license files retained in the installed packages, see [component notices](LICENSES/lmfpd-components.txt) for code embedded in the CLI, Yoga, and the Noto Sans CJK SC Light font used for image prompts. The image also includes Node.js 22.22.1 with its license and third-party notices in `/app/LICENSES/node.txt`.

## Model latency chart

`helper/static/model-latency.js` adapts the chart layout and options from [TokenUsageTrend.vue, sub2api v0.2.30](https://github.com/Wei-Shaw/sub2api/blob/bbdd6de93857a7c3c1a678488f9a963ba4406896/frontend/src/components/charts/TokenUsageTrend.vue) ([LGPL-3.0-or-later](LICENSES/sub2api-LGPL-3.0.txt)). The UI build copies `helper/static/chart.umd.js` unmodified from [Chart.js 4.5.1](https://github.com/chartjs/Chart.js/tree/v4.5.1) ([MIT](LICENSES/chart.js-MIT.txt)). The UMD bundle identifies its embedded [@kurkle/color as 0.3.2](https://github.com/kurkle/color) ([MIT](LICENSES/kurkle-color-MIT.txt)).

## Illustrated guides

The annotated key, payment, redemption, channel status, usage and error-detail screenshots in `helper/static/guides/` show the user interface of [Wei-Shaw/sub2api v0.2.28](https://github.com/Wei-Shaw/sub2api/tree/aa5d53fe81509314f371d53e3b3aa6495ac88b00/frontend/src/views/user) ([LGPL-3.0-or-later](LICENSES/sub2api-LGPL-3.0.txt)), rendered with simulated data. The model-list illustration shows the Helper's own catalog. Client names identify the configuration examples only.

## Offline public model catalog

`helper/resources/public-model-prices.json` contains the unmodified [model-price-repo snapshot](https://github.com/Wei-Shaw/model-price-repo/tree/8994b45430f8944bf4ca735c322a1f069f3727e5) under its [MIT license](LICENSES/model-price-repo-MIT.txt). The pinned SHA-256 matches the `.sha256` published at the same revision. This is a dated public reference, not a record of the operator's costs or a live vendor quote. Replace the JSON, digest, revision and snapshot date together when updating the bundled copy.

## Helper feature icons

Three sidebar icons are recolored from SVG Repo under the [SVG Repo License](https://www.svgrepo.com/page/licensing/#SVG%20Repo): `benchmark.svg` from [Blue Search](https://www.svgrepo.com/svg/547175/blue-search), `catalog.svg` from [Blue Collection](https://www.svgrepo.com/svg/547179/blue-collection), and `ranking.svg` from [Blue VIP Crown](https://www.svgrepo.com/svg/547187/blue-vip-crown). `pricing.svg` and `operations.svg` are original drawings.

## Platform badges and subscription icons

`helper/static/subscription-platform.js` adapts the SVG geometry of [PlatformIcon.vue, sub2api v0.2.33](https://github.com/Wei-Shaw/sub2api/blob/efc24fdc0bc22376cb0c5652960c4637269155b9/frontend/src/components/common/PlatformIcon.vue) and the platform column of [GroupsView.vue](https://github.com/Wei-Shaw/sub2api/blob/efc24fdc0bc22376cb0c5652960c4637269155b9/frontend/src/views/admin/GroupsView.vue). `helper/static/gallery-admin.js` also uses the key glyph from [Icon.vue](https://github.com/Wei-Shaw/sub2api/blob/efc24fdc0bc22376cb0c5652960c4637269155b9/frontend/src/components/icons/Icon.vue). These components are licensed under [LGPL-3.0-or-later](LICENSES/sub2api-LGPL-3.0.txt). TypeSafe / Jev uses the upstream generic globe. The Command Code and Cline marks are credited upstream to `commandcode.ai/favicon/2024/safari-pinned-tab.svg` and `cline.bot/assets/branding/logos/cline-icon-dark.svg`. Names and marks identify platforms or recorded subscriptions only; trademarks belong to their respective owners. No external asset is fetched.

## Payment method logos

`helper/static/payment-icons.js` embeds SVG path data only; nothing is loaded from the network at run time.

- Alipay, WeChat Pay, Stripe and the generic card come from `frontend/src/assets/icons/alipay.svg`, `wxpay.svg`, `stripe.svg` and `payment.svg` of [Wei-Shaw/sub2api](https://github.com/Wei-Shaw/sub2api) at commit `5c2982a81b46e2142d0143d2f83c1ce9c4da1d24`, licensed under GNU LGPL version 3 or later, like the styles above.
- Visa and Mastercard come from the [payment-icons](https://github.com/muffinresearch/payment-icons) set by muffinresearch (`svg/flat/visa.svg`, and the Mastercard mark distributed as [SVG Repo 362011](https://www.svgrepo.com/svg/362011/mastercard/)). UnionPay comes from [SVG Repo 328124](https://www.svgrepo.com/svg/328124/unionpay/). That project states that the icon marks are copyright their respective owners and that the rest of its code is MPL-2.0. Only path data of the marks is embedded here, no code from that project, and the marks are used solely to label which payment method a cost item was paid with. The Mastercard wordmark follows the text colour of the theme.
- PayPal and Tether (USDT) come from [Simple Icons](https://github.com/simple-icons/simple-icons), released under CC0 1.0 Universal.
- 银行转账 reuses the `creditCard` path of the upstream `Icon.vue` already listed above. 现金 uses an original banknote outline.
