# Consilium UI rules

One look, written down as yes/no tests. `python3 tools/uilint.py` checks every rule below against
`server/hud/{index.html,setup.js,bookstats.js}` and fails on the first value that is not on a list.
`tools/check.sh` runs it with the other checks. To change the design, change the list in
`tools/uilint.py` first, then make the code match. Nothing here needs taste to apply.

## The theme in one paragraph

Dark glass over a near-black field (a light twin exists), text in four greys, one accent colour, and red
that means only "failed / stuck / losing money". The accent is the house cyan on shared pages and the
agent's own colour on that agent's pages (`body[data-agent]`). An agent's avatar, chat bubbles and question
card always carry that agent's own colour, wherever they appear (`.ag-<id>`). Panels that float over the
canvas are "membranes": translucent, blurred, softly uneven corners that breathe. Everything else is a
flat card with a hairline border.

## Where styles live

- All CSS is in the one `<style>` block of `index.html`. `setup.js` and `bookstats.js` carry none.
- That block starts with the token list between `/* tokens */` and `/* end tokens */`. A colour, font
  stack, easing curve or blur is written there once and nowhere else.
- After the tokens: shared building blocks (glass, card, label, button, pill, input), then one section per
  view, then the helper classes. A new view reuses the building blocks by adding its selector to them.

## Rules (number = the lint's rule id)

| # | Rule | Allowed |
|---|------|---------|
| R1 | Colour comes from a token | `var(--t1…t4)`, `var(--acc)`, `rgba(var(--accc),a)`, `var(--red)`, `rgba(var(--redc),a)`, `rgba(var(--fgc),a)`, `rgba(var(--bgc),a)`, `var(--line/--line2/--card/--float/--solid/--void/--ink/--white/--drop/--glow)`. No hex or rgb() outside the token block. |
| R2 | Retired names stay retired | never `--holo --gold --marble --stone --dim --amber --green --paper --glass…` |
| R3 | Font family comes from a token | `--serif` (names, big numbers), `--sans` (everything), `--mono` (labels, figures, code), `--read` (long documents) |
| R4 | Type scale, px | 10 · 11 · 12 · 13 · 14 · 15 · 17 · 20 · 24 · 28 |
| R5 | Weights | 400 · 500 · 600 |
| R6 | Letter-spacing | 0 · .02em · .06em · .1em · .16em · .34em |
| R7 | Corners | 0 · 4 · 8 · 12 · 16 · 24px · 999px (pill) · 50% (circle) · `--m1/--m2/--m3` (membranes) · a plain percentage (blob shapes) |
| R8 | Motion | under one second: .15 · .2 · .35 · .45 · .6 · .75s. Curves only `var(--out)`, `var(--in)`, `var(--pop)` or a keyword |
| R9 | Blur | `var(--blur)` for floating glass, `blur(6px)` for the veil behind a modal |
| R10 | Layers (z-index) | 1 2 3 4 (inside a page) · 40 messages · 50–53 veil, sheet, questions · 55 58 setup · 60 toast · 70–74 menu, search, learn · 80 drop target |
| R11 | `!important` | only for a state that must win (`.leaving`, `.closed`, `.wx.full`, `[hidden]`) and reduced motion |
| R12 | No fixed inline style | markup may carry `style=""` only for a computed value (`${…}`), a custom property, or `display:none` on something the script reveals |
| R13 | One rule per selector, nothing dead | no selector written twice, no class or animation that nothing uses |
| R14 | Size budget | per file, in `tools/uilint.py`; only ever lowered |

## Meaning (what the lint cannot see, so keep it)

- **Text**: `--t1` what you read, `--t2` what explains it, `--t3` labels and hints, `--t4` barely there.
- **Accent** marks the one thing to do next and what is alive. **Red** is failure only. No third colour.
- **Main action**: `.btn.prime` (one per card). Everything else `.btn`, `.btn.quiet`, `.btn.sm`.
- **Labels**: `.kicker` (small caps, mono) above a thing; `.pill` for a state; `.due` for time left.
- **Helpers** (the only classes markup may use for spacing and colour): `.c-red .c-acc .c-t1 .push .m0
  .mt .mt2 .mb .hrow .vcol .cols2 .w1–.w4 .wf .sp .muted .small`.
- **Size and position = priority.** The thing that needs the owner is the biggest and highest; order is visible.
- **Motion stays inside its bubble.** Breathing shapes (`memb`, `membc`, `tvWob`, `tvWob2`, `morph`,
  `mbob`, `wdrift`, `scan`) are held by one clock in `index.html` and advanced 12 times a second; add a new
  slow ambient animation to that `SLOW` list. The two canvases run at 30 frames a second when idle and at
  full rate for three seconds after any input or view change.

## Checking a change

1. `python3 tools/uilint.py -v` → `OK: 0 violations`.
2. Look at the page in both themes. For a wide change, compare every view before and after with a
   read-only browser walk (never click approve / send / save on real items).
