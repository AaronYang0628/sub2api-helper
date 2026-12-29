# Gallery administration browser regression

Run with a local Chromium and the same Playwright installation used by
`tests/native_ui` and `tests/benchmark_ui`:

```sh
HELPER_PLAYWRIGHT_PATH=/path/to/playwright-core \
HELPER_CHROMIUM_PATH=/usr/bin/chromium node tests/gallery_admin/test.cjs
```

The fixture serves the real administration assets and a local mock API. It
checks the four vertically stacked gallery sections (configurations, shared
comparison, artwork preview, and generation logs), viewport-based lazy loading
without duplicate fetches, in-page section navigation, filters, pagination, the
comparison draft across pages, the unsaved-change guard, modal editing, schedule
toggles (including stale configuration and failed writes), explicit generation
confirmation, revoked keys, failed saves, catalog retry, inert names, 320/390px
mobile layout, and viewer/observer/timer cleanup on exit.
It also verifies one shared prompt for multiple dynamic groups, comparison
progress, paused membership suppressing individual generation, and exiting a
comparison while keeping its history and restoring individual controls.
It does not call models, external services, or use real API keys.

The same run covers the model picker (the list each Key really offers, an
explicit custom name, a late reply for a Key left meanwhile), test generation
(confirmation, one paid request, the reply in a sandboxed frame, a pass shown
separately from a successful reply) and the test flag that withholds a timer
or a new comparison member. The fixture loads the real `gallery-view.js` for
the sandbox renderer and the management work modal; only the feed is stubbed.
