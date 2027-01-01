# Native row bridge browser regression

The standalone fixture copies the native v0.2.22 table/card identity and action
structure. It loads the same `guide-steps.js` + `key-guide-ui.js` + `native.js` bundle as the native
entry point and the combined step/native styles, then exercises mocked same-origin row, guide, key-detail and scheduled-test plan APIs. The included `heartbeat.cjs` checks visible-row reads, ordering, editor refresh, throttling and mobile layout. No real service or credentials are
used. Native upstream CSS is compiled to a temporary directory for this run;
tracked CSS is untouched.

Requirements: Node.js, `npm --prefix ui ci`, Chromium, and Playwright or
`playwright-core`. Run from the repository root:

```sh
HELPER_PLAYWRIGHT_PATH=/path/to/playwright-core HELPER_CHROMIUM_PATH=/usr/bin/chromium \
  node tests/native_ui/test.cjs
```

With the same environment, `node tests/native_ui/polls.cjs` covers the original announcement editor, popup and bell details, and `node tests/console_ui/group_costs.cjs` exercises the monthly allocation editor. `node tests/native_ui/campaigns.cjs` covers the signed-in activity banner and clock. `node tests/console_ui/group_ops.cjs` covers promotion scheduling and price synchronization. These are standalone offline suites using the production components.

Without `HELPER_PLAYWRIGHT_PATH`, the runner tries the installed `playwright-core` package.
Screenshots and temporary CSS are written under a new `/tmp/helper-native-ui-*`
directory, printed when the test completes.
