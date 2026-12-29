import upstream from './upstream.tailwind.config.js';
import { fileURLToPath } from 'node:url';

// Only the brand ramp is configurable. Preserve upstream's semantic colors and
// the opacity modifiers used by its components (e.g. dark:bg-primary-900/30).
const { extend } = upstream.theme;
const primary = Object.fromEntries(Object.keys(extend.colors.primary).map(step =>
  [step, `rgb(var(--helper-primary-${step}) / <alpha-value>)`]));

export default {
  ...upstream,
  theme: {
    ...upstream.theme,
    extend: { ...extend, colors: { ...extend.colors, primary } }
  },
  content: [fileURLToPath(new URL('../helper/static/*.{html,js}', import.meta.url)),
    fileURLToPath(new URL('../helper/public-guide.html', import.meta.url)),
    fileURLToPath(new URL('../site/*.{js,mjs,html}', import.meta.url))]
};
