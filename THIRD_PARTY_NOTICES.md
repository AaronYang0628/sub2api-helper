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

The generated stylesheet is included in the Docker image with the corresponding
upstream style source, adapters, build configuration, and license notices so it
can be regenerated or replaced. Other third-party packages retain their own
licenses in their installed distributions.

## Payment method logos

`helper/static/payment-icons.js` embeds SVG path data only; nothing is loaded from the network at run time.

- Alipay, WeChat Pay, Stripe and the generic card come from `frontend/src/assets/icons/alipay.svg`, `wxpay.svg`, `stripe.svg` and `payment.svg` of [Wei-Shaw/sub2api](https://github.com/Wei-Shaw/sub2api) at commit `5c2982a81b46e2142d0143d2f83c1ce9c4da1d24`, licensed under GNU LGPL version 3 or later, like the styles above.
- Visa and Mastercard come from the [payment-icons](https://github.com/muffinresearch/payment-icons) set by muffinresearch (`svg/flat/visa.svg`, and the Mastercard mark distributed as [SVG Repo 362011](https://www.svgrepo.com/svg/362011/mastercard/)). UnionPay comes from [SVG Repo 328124](https://www.svgrepo.com/svg/328124/unionpay/). That project states that the icon marks are copyright their respective owners and that the rest of its code is MPL-2.0. Only path data of the marks is embedded here, no code from that project, and the marks are used solely to label which payment method a cost item was paid with. The Mastercard wordmark follows the text colour of the theme.
- PayPal and Tether (USDT) come from [Simple Icons](https://github.com/simple-icons/simple-icons), released under CC0 1.0 Universal.
- 银行转账 reuses the `creditCard` path of the upstream `Icon.vue` already listed above. 现金 has no logo.
