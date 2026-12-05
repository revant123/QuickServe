# React Bits (vendored)

Components from [React Bits](https://reactbits.dev), TypeScript + plain CSS
variants (`<Name>-TS-CSS`), copied from the registry on 2026-12-05:
`https://reactbits.dev/r/<Name>-TS-CSS.json`. They need no npm packages.

Pages don't import these directly: they use the wrappers in
`src/components/motion/`, which set QuickServe's colours and defaults.

| Component | Used for |
|---|---|
| ShinyText | Hero eyebrow on the home page |
| TiltedCard | Hero thali picture (never on listing grids) |
| SpotlightCard | Restaurant, dish and partner stat cards |
| ClickSpark | The Add button on the menu |
| Counter | Cart bar count and total, partner numbers |
| LatticeLoader | The food assistant's "thinking" state |
| StarBorder | Partner orders waiting to be accepted |
| HoldButton | Hold to open the Reject dialog (partner orders) |

## Changes from upstream

Kept small. All but the ClickSpark change are only for QuickServe's strict settings:

- `noUncheckedIndexedAccess`: `!` or a default where an index is always in
  range (Counter, ShinyText, StarBorder, TiltedCard, ClickSpark).
  TiltedCard's spring `step()` reads values into locals instead.
- "Latest value" refs (`settingsRef.current = settings`) are written in a
  `useLayoutEffect` instead of during render.
- ClickSpark ignores clicks on a disabled button or inside `[data-no-spark]`
  (so the cart's "−" button doesn't spark).
- HoldButton's "Press and hold…" hint is `aria-hidden`, so it's the button's
  description only, not part of its name too.
- `eslint.config.js` turns off a few React Compiler checks for this folder only.

## Updating or adding a component

Don't use `npx shadcn add` (or the shadcn MCP server's add command) to write
these files: shadcn 4.24.1 corrupts string literals on the way in. For example,
`rgba(255, 255, 255, 0.08)` becomes `rgba(255, 255, 0.08)` and `e.key === ' '`
becomes `e.key === ''`, which breaks the Space key. Use the registry or MCP
server to find and read components, then copy `files[].content` from the
registry JSON as-is and re-apply the changes above.
