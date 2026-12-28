# Skeuo UI notes

The chat views, the app shell (sidebar, page headers, toasts) and the usage dashboard use a skeuomorphic design
language: layered physical surfaces, tactile controls, rich but calm colour, CSS-only textures. "iPhone-like"
means the feel only: no Apple marks, logos, SF fonts or copied assets (system font stack from `app.css`).

## Files
- `frontend/src/lib/styles/skeuo.css` — tokens + classes (imported by `app.css`, inside `@layer components`, so
  Tailwind utilities on the same element still win).
- `frontend/src/lib/components/skeuo/` — primitives: `Surface`, `TactileButton`, `SegmentedToggle`, `Gauge`,
  `Odometer`, `Led`, `BarList`, `TimeChart`, `Panel` (`index.ts` re-exports them).
- Tailwind colours `bg-sk-surface`, `text-sk-muted`, `border-sk-line`, `text-sk-cool` … map to the tokens.

## Tokens (CSS custom properties, `:root` = light, `.dark` = dark)
| group | tokens |
|---|---|
| ground / surfaces | `--sk-canvas`, `--sk-canvas-2`, `--sk-surface`, `--sk-surface-top/bottom` (bevel gradient), `--sk-inset(-2)`, `--sk-glass`, `--sk-line(-strong)` |
| ink | `--sk-ink`, `--sk-ink-2`, `--sk-muted` (all ≥ 4.5:1 on surfaces and canvas), `--sk-faint` (decoration / large text only) |
| accents | cool `--sk-cool(-2, -ink, -soft)` = Standard engine / primary action; warm `--sk-warm(-2, -ink, -soft)` = Evidence engine; `--sk-on-accent` |
| status | `--sk-ok/-warn/-bad(-soft)`, `--sk-info` (always with an icon or word) |
| depth | `--sk-shadow-raised`, `--sk-shadow-float`, `--sk-shadow-inset`, `--sk-shadow-pressed`, `--sk-highlight(-soft)`, `--sk-bevel` |
| texture | `--sk-noise` (inline SVG feTurbulence, data URI), `--sk-linen`, `--sk-metal` (brushed), `--sk-noise-opacity` |
| shape / motion | `--sk-radius(-s,-l,-xl)`, `--sk-spring` (overshoot cubic-bezier), `--sk-ease`, `--sk-dur`, `--sk-target` (40 px, 44 px on coarse pointers) |
| focus | `--sk-focus`, `--sk-focus-ring` |
| data viz | `--sk-series-1…8` (fixed-order categorical set, validated CVD-safe; light and dark steps), `--sk-grid` |

## Classes
Surfaces `.sk-canvas` (linen + grain + top light), `.sk-raised`, `.sk-inset`, `.sk-glass` (translucent bar with
backdrop blur), `.sk-card` (+ `.sk-card--lift`), `.sk-plate` (brushed metal) + `.sk-screw`, `.sk-sidebar`,
`.sk-nav` / `.sk-nav--active`. Controls `.sk-btn` (+ `--primary --warm --ghost --round --sm`; presses down 1 px with
an inner shadow), `.sk-seg` / `.sk-seg__thumb` / `.sk-seg__opt` (segmented control), `.sk-chip`, `.sk-field`,
`.sk-badge` (+ `--cool --warm --ok --warn --bad`), `.sk-led` (+ `--ok --warn --bad --info --warm --off --pulse`).
Chat `.sk-bubble-user`, `.sk-bubble-assistant`, `.sk-composer`. Text `.sk-ink`, `.sk-ink-2`, `.sk-muted`,
`.sk-engrave` (letterpress label), `.sk-num` (tabular numbers). Motion `.sk-spring-in`. Focus `.sk-focusable`.

## Primitives
- `<TactileButton variant size round icon label href pressed>` — icon-only buttons must pass `label`
  (aria-label + tooltip).
- `<SegmentedToggle label value options onChange busy compactLabels>` — ARIA radiogroup with roving tabindex:
  Tab reaches the selected option, ←/→/↑/↓ move and select, Home/End. Options carry icon + label; `tone`
  (`cool`/`warm`) tints the sliding thumb. `compactLabels` hides text below `sm` (kept as aria-label).
- `<Gauge value max label unit zones format note untrackedText>` — `value=null` parks the needle and prints
  "not tracked yet" (never a fake zero). `role="img"` with the full reading in its label; the value is printed.
- `<Odometer value label format>` — rolling digit wheels; one aria-label with the formatted number.
- `<Led status label>` — the label carries the meaning, the light reinforces it.
- `<BarList rows label format>` — level meters with the value as text.
- `<TimeChart buckets series mode label colors names>` — stacked columns or 2 px lines on one axis, legend for ≥ 2
  series, hover + keyboard (focus the chart, ←/→/Home/End) readout, "Show table" for the numbers.
- `<Panel title icon description status>` — embossed plate section with a real heading.

## Accessibility decisions ("happy for everyone")
- Contrast: text tokens are AA in both themes; accent fills that carry text were darkened until white text is
  ≥ 4.5:1 (light: thumb / bubble gradients start at `#3369d4` / `#3a73dc`, warm `#b95a14`; dark uses dark ink on
  light accents). Links in answers use `--sk-cool-ink`. Grey Tailwind text (`base-400/500`) was replaced by
  `--sk-muted` in the sidebar.
- Never colour alone: engines are blue + magnifier "Standard" / orange + layers "Evidence" (blue/orange stays
  distinct for common CVD types); status badges and LEDs always have an icon or a word; charts have legends,
  readouts and tables; channel hit rates say "healthy / low / poor".
- Keyboard: every control is a native button/link/input or an ARIA pattern with keys; visible focus ring
  (`--sk-focus-ring`); the composer chip remove buttons appear on focus (not hover only).
- Touch targets: `--sk-target` 44 px on `(pointer: coarse)`; small buttons/chips grow to 44 px there.
- `prefers-reduced-motion`: springs, needle swings, odometer rolls, LED pulses, hover lifts, tilt and press
  transforms are off. `prefers-contrast: more`: textures and blur off, stronger lines, darker muted ink.
  `forced-colors: active`: surfaces get system-colour borders, the selected segment an outline.
- Screen readers: chat log is `role="log"`; each message says who wrote it and which engine answered; engine
  changes are announced in a polite live region; toasts carry a spoken "Error:/Done:/Note:" prefix.
- Responsive: page headers wrap their actions; the engine toggle collapses to icons below `sm`; dashboard grids
  collapse to one column; tested at 390 px wide.

## Engine toggle (chat header)
The segmented control shows the engine the server confirmed: the PATCH response must echo `engine`, otherwise the
change is rolled back with a toast ("is the Eidos API up to date?"). A chat re-read racing an in-flight change keeps
the pending value. It is never disabled; during an answer a change applies from the next question. Every message
and regenerate sends `engine` explicitly, and each assistant message shows a badge from `meta.engine` (with
"…" while waiting, and a note when the answering engine differs from the requested one).

## Adopting the style on other pages (Admin, Copilot, Library…)
1. The shell already gives every page the textured canvas and a glass `PageHeader`.
2. Wrap groups in `<Panel>` (instrument plate) or `class="sk-card p-4"`; wells/inputs: `sk-inset` / `sk-field`.
3. Buttons: `<TactileButton>` or `class="sk-btn"` (+ `sk-btn--primary` for the main action); tab bars:
   `<SegmentedToggle>`; status pills: `sk-badge sk-badge--ok` + icon.
4. Replace `text-base-400/500` on light surfaces with `sk-muted` (AA).
5. Numbers: `sk-num`; small caps labels: `sk-engrave`. Charts: the dashboard primitives (no chart library).
