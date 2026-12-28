---
name: ensemble-design
description: The visual system and navigation rules for the Ensemble dashboard UI — colour tokens and what each one means, type/space/shape scale, component specs and their states, and the rules that keep new UI consistent. Read this before writing or changing any markup or CSS in index.html, session.html or fileview.html, before adding a colour, and before adding a control to the top bar.
---

# Ensemble design system

Every UI change in this project follows this document. It exists because the dashboard grew feature by
feature until one warm red was doing eight different jobs — primary action, focus, selection,
highlight, drag target, "live", "busy", "needs you" — and when every signal is the same colour, no
signal reads. The product owner's words were *"too much red… I struggle to navigate and identify
things."* Those were the same complaint twice.

The full reasoning lives in `design.md` in the task folder for
*Redesign the dashboard: Jira-like visuals and navigation*. **This file is the enforceable short form.
Where they disagree, `design.md` is right and this file gets fixed.**

The house style is Jira/Atlassian: a calm blue-grey ground, squarer than it is round, colour reserved
for meaning. No build step, no framework, one file per page, CDNs already in use only.

---

## 1. The one rule that matters most

There are **two kinds of colour** and they are never the same variable.

| Layer | Tokens | Themeable | Means |
|---|---|---|---|
| **Interaction** | `--accent`, `--accent-*`, `--selected-*`, `--link` | **Yes** — the user's accent picker | *What you can do.* Primary button, links, focus-adjacent borders, selected tab, selected row. |
| **Semantic** | `--c-*`, `--run-*`, `--prio-*`, `--agent-*`, `--match-*`, `--focus-ring` | **No** — fixed in meaning in every theme | *What is true.* Status, priority, health, identity, warnings. |

The user can set `--accent` to hot pink. **After that, every status colour must still mean what it
meant.** If a change you make would repaint a status, a priority arrow, a run dot or the focus ring
when the accent changes, the change is wrong.

`--focus-ring` is fixed and **not** user-overridable. It used to be `--accent`, which meant a pale
custom accent silently removed the visible focus indicator. Focus is not decoration.

### Where `--accent` is allowed

Primary buttons · links · the selected tab's underline · selected row / selected nav background
(via `--selected-bg` / `--selected-fg`) · focus-adjacent input borders · **the active drop target**.

**Nowhere else.** In particular, never for: hover states (use `--hover`), category headers, tree
selection, search highlights, chips that carry status, the user's own chat bubbles, or "live"
indicators. If you are reaching for the accent to say *"this one is special"*, you want `--selected-bg`
or a semantic token instead.

**The drop target is deliberately on the allowed list**, and it is the one case worth explaining
because the first draft of this file got it wrong. A drop target is not decoration saying "this is
highlighted" — it is a live affordance saying *"release here and it lands"*, which is squarely "what
you can do". What was wrong before was its **weight**, not its hue: a 12–14% accent fill across a whole
row shouts. The calm form is `--selected-bg` plus a 2px `--accent` inset, and it is the same in every
view — board column wells and list rows alike. One treatment, because a user dragging something should
not have to learn two.

---

## 2. Tokens

Copy from `index.html`'s `:root`. Never introduce a raw hex in a rule. If you need a colour that isn't
here, you are either misusing an existing meaning or the system needs a new token — raise it, don't
inline it.

### Theme — light unless the user chooses otherwise

**The dashboard is light by default. It does not follow the OS setting unless the user picks System.**
The product owner approved a light design, and for four slices the build silently went dark on every
machine set to dark mode — including his and both agents' — so nobody saw the approved design until
his first look, and it looked nothing like the mockup.

- **A theme is a complete token set.** Light lives on bare `:root`. Every other theme lives **once**,
  under `:root[data-theme="<name>"]`, and sets every colour token for its ground: neutrals,
  interaction, and the semantic tokens' shades. The themes are Light (default), Dark, Dim, Paper,
  High contrast (`contrast`), Fjord and IntelliJ Dark (`intellij-dark`), plus System, which resolves
  to Light or Dark.
- **A theme changes a semantic colour's shade, never its meaning.** Amber is "needs you" in every
  theme and red is "wrong" in every theme. Each theme's pairs are measured on that theme's ground.
- **Adding a theme:** add its block to all three pages with the same token names as the Dark block,
  add its name and ground (`light` or `dark`) to the `SCHEME` map in each page's head script, add it
  to the hub's allowed `theme` values in `dashboard.py` (Settings › Appearance's tiles are built
  from `cdTheme.themes`, so it shows it by itself; give it a label and
  swatch colours in `THEME_INFO` in `index.html`), then measure every
  pair in §3 on it, including its `--code-*` set in `fileview.html` (see *Code* below). The ground
  picks which way the accent's hover mixes.
- **The choice follows the person, not the browser.** It is stored on the hub (`settings.theme`) so
  every device agrees. `localStorage['cd-theme']` is only the first-paint cache: the head script
  applies it before first paint, then fetches the hub's value and adopts it if it differs. If the
  hub has none yet, the page hands the hub its own, so a choice made before is kept.
- **Every look choice is on one page: Settings › Appearance (#407).** Theme, Accent, Chat as a log,
  PO team activity, Send box, Project icons, Full names on hover and Inbox highlight; the account
  menu has one row, *Appearance…*, naming the theme and accent in effect (`#me-appearance-cur`), that
  opens it (no Theme or Accent submenu, no flyout). Themes are tiles, four a row on a computer and a
  phone, every theme in `cdTheme.themes` plus Match system, each drawn in its own theme's tokens
  (read from the stylesheet, so a new theme draws itself); accents are swatches from
  `ACCENT_CHOICES` plus Theme default (painted in the shown theme's own accent) and a Custom swatch
  when the colour is not a preset, with `#accent-input` for any opaque CSS colour. Both groups are
  `role="radiogroup"` with arrow keys, Home and End. Rows that do nothing on a phone say *Computer only*.
- **Appearance is the one Settings page with a Save.** A click previews at once, on the page and in
  every chat frame (`window.CD_PREVIEW` on the top page, read by each page's head script before its
  cache), and stores nothing: no cache, no hub, no other tab moves. While the preview differs from
  what is saved, the bar at the page's foot says *Previewing … (saved: …)* with Cancel and Save.
  Save sends every changed key in one hub write; the caches are written only after it succeeds. A
  failed save keeps the preview and the bar, so Save can be tried again; a choice made while a save
  is out stays previewed. Leaving the page (another tab, closing Settings) is Cancel. A choice saved
  on another device shows within 5 seconds (`cdTheme.sync`) unless it is being previewed here.
- **A floating panel scrolls itself.** The page is a fixed-height shell, so a tray or panel dropped
  from the bar is `position: fixed` with a `max-height` of the room under its button and
  `overflow-y: auto`; it never relies on the page to scroll it into view (Settings lost its lower
  sections that way in #124).
- **Never key a colour off `@media (prefers-color-scheme)` directly.** It needs a second copy of a
  theme block, and a build that follows the OS by default is exactly how this one drifted from its
  mockup.
- `index.html`, `session.html` and `fileview.html` carry the same head script and listen for
  `storage` events, so the dashboard, the balloon and the file view never disagree.
- **The chat follows the theme.** A task folder's terminal colour scheme recolours its chat only
  when the owner switches it on for that task ("Chat in terminal colours" in the task's ⋯ menu,
  "🎨 Chat colours" in the balloon). It is off by default.
- Wrap storage access in `try/catch`. If the script fails or storage is blocked, no `data-theme` is
  set and `:root` gives light — the safe default.
- **Review in every theme, and the owner's first.** Four slices were built and reviewed only in dark
  because both agents' environments were dark-mode.

#### IntelliJ Dark token table

The seventh theme follows JetBrains' New UI Dark palette in
`expUI_dark.theme.json` at commit `67cf4cce8f6dfcee490b0e802e041d6d413b86b7`. Its ground is
IntelliJ Gray1 and its panels are Gray2. `--fg-muted`, `--accent`, `--c-success-bold` and
`--c-danger-bold` are the smallest AA nudges from Gray9, Blue9, Green7 and Red7 respectively; all
other values below are palette colours or functional alpha blends of them.

| Role | Ensemble tokens | IntelliJ Dark values |
|---|---|---|
| Grounds | `--bg`; `--surface`; `--surface-sunken`; `--surface-overlay` | `#1E1F22`; `#2B2D30`; `#2B2D30`; `#1E1F22` |
| Text | `--fg`; `--fg-subtle`; `--fg-muted`; `--fg-disabled` | `#DFE1E5`; `#B4B8BF`; `#A2A4AC`; `#6F737A` |
| Edges and action grounds | `--border`; `--border-strong`; `--hover`; `--pressed` | `#393B40`; `#5A5D63`; `#393B40`; `rgba(255,255,255,.15)` |
| Interaction | `--accent`; `--accent-fg`; `--focus-ring` | `#78A4FA`; `#1E1F22`; `#3574F0` |
| Neutral | `--c-neutral-bg`; `--c-neutral-fg`; `--c-neutral-bold` | `#393B40`; `#B4B8BF`; `#A2A4AC` |
| Progress | `--c-progress-bg`; `--c-progress-fg`; `--c-progress-bold` | `#25324D`; `#B5CEFF`; `#78A4FA` |
| Success | `--c-success-bg`; `--c-success-fg`; `--c-success-bold` | `#253627`; `#D4FAD7`; `#6EB473` |
| Warning | `--c-warning-bg`; `--c-warning-fg`; `--c-warning-bold` | `#3D3223`; `#F2C55C`; `#F2C55C` |
| Danger | `--c-danger-bg`; `--c-danger-fg`; `--c-danger-bold` | `#402929`; `#F2B1AA`; `#E58C8C` |
| Discovery | `--c-discovery-bg`; `--c-discovery-fg`; `--c-discovery-bold` | `#2F2936`; `#D4B8F9`; `#B589EC` |
| Search match | `--match-bg`; `--match-fg` | `#5E4D33`; `#FCEBA4` |
| Code | `--code-kw`; `--code-str`; `--code-num`; `--code-fn`; `--code-ty`; `--code-attr`; `--code-meta`; `--code-tag` | `#C4A0F3`; `#A0DBA5`; `#83ACFC`; `#B5CEFF`; `#F5D273`; `#7DCEC5`; `#F5BD98`; `#9BDDD6` |
| Diff | `--diff-wash` | `100%` against Green1 / Red1 semantic grounds |

### Neutrals

```
--bg  --surface  --surface-sunken  --surface-overlay
--fg  --fg-subtle  --fg-muted  --fg-disabled
--border  --border-strong  --hover  --pressed
```

`--surface` always sits above `--bg`. Cards, rows, panels and the top bar are `--surface`; board
column wells and table heads are `--surface-sunken`.

### Semantic: six meanings, three tokens each

Every hue is `-bg` (lozenge wash) / `-fg` (text on that wash) / `-bold` (solid dot, bar, icon).
**Never invent a fourth variant.**

| Token stem | Means | Used for |
|---|---|---|
| `--c-neutral` | nothing in particular | Backlog, To do, Paused, "not started", counts |
| `--c-progress` | under way | In progress, "running", an agent working |
| `--c-success` | good / finished | Done, clean repo |
| `--c-warning` | needs a human eventually | Waiting for you, Stalled, uncommitted changes |
| `--c-danger` | **wrong, or destroys data** | Blocked, Agent gone, delete/end controls |
| `--c-discovery` | set aside for judgement | In review, new |

**There is exactly one red.** `--c-danger` means something is wrong or this control destroys data.
Nothing else is red, ever.

**A state that is fine shows no colour.** Colour appears only when something needs someone. A meter
(the plan-usage bar is the model) is `--c-neutral-bold` while the allowance is fine, `--c-warning-bold`
when it warns, and `--c-danger-bold` only when a limit is actually reached. "Fine" is not
`--c-success` (nothing succeeded) and not `--c-progress` (consumption is not "under way").

**Uncertain is not wrong.** A stale or untrusted reading is `--c-warning`, never `--c-danger`, so red
stays unambiguous for the state that is actually broken. Mark it with a glyph, not a shade, and pick
the glyph that states what is known: the usage chip writes `≥ N%` for a reading that is a floor, `—`
for rolled over, `?` for reset unknown. "Approximately" (`~`) was proposed once and would have
misstated a floor.

### Run state — what a process is doing

`--run-working` (the success-bold shade: an agent working now, as the hub reads its turn — its
hooks, Claude's status file, else the screen — and nothing else; never a terminal that only runs,
never a Done task, never a recent write — GitHub issue 13, #193) · `--run-idle` (the neutral-bold
shade, drawn as a ring on dots: a terminal that runs and does nothing) · `--run-off`. There is no
`--run-live`. This is **separate from workflow status** and is
never a board column. Only `--run-working` pulses; nothing else in the product animates. Disable the
pulse under `prefers-reduced-motion`.

### Priority

`--prio-1` … `--prio-5`, highest to lowest. **Do not redraw the arrow icons and do not change the
hues** — they already match Jira's ramp. `--prio-3` (medium) keeps reduced opacity: the default should
not draw the eye.

### Agent identity

`--agent-claude-bg/-fg`, `--agent-codex-bg/-fg`. An avatar says **who**, never **what**, so these sit
outside the semantic six. They were briefly `--c-discovery` and `--c-progress` and produced an avatar
rendering the *identical* fill as the `In review` lozenge in the same row.

**Adding a third agent kind: its pair must clear 4.5:1 in every theme.** The avatar letter is 11px
bold, below the large-text threshold, so there is no exemption. Note that `claude` and `codex` both
begin with **C** — colour is load-bearing in that circle, not decorative.

### Task identity (#401)

`--c-task-1` … `--c-task-5` (raspberry `#B34981`, teal `#047B85`, olive `#647612`, clay `#9D6044`,
plum `#8A5A9C`), on `:root` of `session.html`, one set for every theme. Used only in **Chat as a
log** (Settings › Appearance › Chat, the hub's `chatLog`; `<html data-chat-log="on">`, a computer
only): a task's agents' labels (engineer, reviewer, another seat) take task number % 5 + 1
(`data-tc`), the same colour in its own chat and in its PO's chat, white text. The person's label is
`--accent`; the PO's keeps its project colour; the hub and an outside sender stay neutral.

They say **which task**, never **what**: each clears 5:1 with white, and each sits ≥ 0.07 OKLab from
every success / warning / danger / progress / discovery / neutral fg and bold token of all themes and
from the default accent, and ≥ 0.086 from each other. A sixth needs the same measurement.

### Tool identity

`--tool-points` (Needs you, amber) · `--tool-changes` (green) · `--tool-workspace` (Files, blue) ·
`--tool-board` (violet) · `--tool-spec` (teal) · `--tool-list` (the task list, orange) ·
`--tool-inbox` (the Inbox, olive; #302) · `--tool-ink` (a drawing on a tile of one of them). Each tool's icon is drawn in its own colour so
the strip can be scanned the way IntelliJ's tool windows are (#166). Like an avatar, a tool
colour says **which**, never **what is true**: it is not a status, so it sits outside the
semantic six, and nothing else uses these tokens but Create's menu, whose tiles take the colour
of the tool a new thing lands in. The hues are the app icon's (its lanes and its
blue to violet ground); orange, not coral, so nothing reads as the one red.

- **3:1 or better** (WCAG 1.4.11, a graphic) on `--surface` (the button), `--surface-sunken` (the
  strip) and the hovered button, in every theme; measured 4.19 to 8.6. `--tool-ink` clears 3:1
  on each colour. `py tools/make_tool_icons.py --preview DIR` prints the table.
- **The drawings and the renderer are one place:** `TOOL_GLYPH` and `toolIcon(id)` in
  `index.html`. Never draw a tool's icon again elsewhere; call `toolIcon`. Its SVG is
  `class="ti ti-<id>"`, painted in `currentColor`, and `.ti { color: var(--ti) }` gives it the
  tool's colour. **Where one colour is needed, set `--ti: currentColor`**: the open tool's
  button does (`--selected-fg`, as every selected control).
- **A drawing per tool, each its own silhouette at 16px:** Needs you a speech bubble with a
  question, Changes a branch with solid commits, Files a folder with its tree, Board three lanes
  with cards (the app icon's lanes), Spec a page with a check, the task list rows with state dots
  and one row selected, the Inbox a tray with an arrow coming down into it. 24-unit grid, 1.8 outline, a 22% tint of the same colour under it.
- **Styles:** `glyph` (shipped), `tile` (the drawing on a tile of the tool's colour, as the app
  icon) and `dot` (the drawing in the button's colour, a dot of the tool's). Switching is
  `py tools/make_tool_icons.py tile`; the comparison is `Documents/#166 Tool icons.md`.
- They appear on the tool strip, the task list's strip, the Panels menu (16px, before the name),
  a popped-out tool's window tab (a tile, `pdPopIconHref`, in the theme's colours) and Create's
  menu (New ‹board word›…: the board's drawing on its tile, `cmIcon`).

### Search match

`--match-bg` / `--match-fg`. Fixed, for the same reason as the focus ring. A match must be *found by
eye on a quiet surface* — a neutral tint would be a few percent of contrast, and would vanish entirely
on a hovered row, which is exactly when the user is pointing at it.

### Code

`--code-kw` · `--code-str` · `--code-num` · `--code-fn` · `--code-ty` · `--code-attr` · `--code-meta` ·
`--code-tag` · `--code-com`. Syntax colours for code, highlighted by the product's own highlighter,
`static/hl.js` (the global `HL`): **no CDN**, because the hub is read over a tailnet that may have no
route out, and a highlighter that never arrived left every file grey. `fileview.html` (the Workspace
viewer) and `index.html` (the Changes tab's diffs) both load that one file; **never copy it into a
page**. Tokens, though, are per page: each page that highlights carries the `--code-*` set in every
theme block, with the same values, and its own `.tk-*` rules.

- **One hue per job, and no red.** Red means wrong, and a keyword is not wrong. A log's `ERROR` is, so
  it is `--c-danger-fg`; `WARNING` is `--c-warning-fg`. A diff row's ground is `--diff-add-bg` /
  `--diff-del-bg` (see *Diff* in §4), a hunk header `--c-progress-bg`; the code on them keeps its code
  colours.
- **Measured on every ground code sits on** (`--surface`, `--surface-sunken`, `--bg`): 5:1 or better on
  the light grounds, 6:1 on Dark and Dim (a colour at the bare minimum reads as dim there), 5:1 on
  Fjord, 7:1 in High contrast. Comments are `--fg-muted`, so they meet its floor.
- **High contrast is the owner's theme; judge code there first.** At 7:1 a green or teal reads as black,
  so its strings are blue and its hues are fully saturated.
- Line numbers are drawn (`::before` with `attr(data-n)`), never text: selecting, copying and the
  comment layer's offsets must see exactly the file.

### Layout

`--header-h` (49px: 48px bar + 1px border) · `--chrome-h` · `--sidebar-w` · `--detail-w` (a phone's
task, only) · `--list-w` (the task list on the left in layout A: `--sw-w` while `body.sw-on`, else 0; with the list in its dock,
#137, where the page starts, and `--list-r` / `--list-t` / `--list-b` the other sides, set by `ldInsets`) · `--conv-w`
(880px, the reading column of a task's Spec and Details in the middle; a chat is not held to it, #236:
see *The middle* in §5).

**Never hard-code a header offset.** Nine literal `49px`/`56px`/`266px` values used to tie the sticky
table head, the sidebar, the detail panel, the notifications tray, the settings panel and the
Workspace and Changes tab heights to the bar's height. Use the token.

### Type, space, shape

- `--fs-100` 11/16 · `--fs-200` 12/16 · `--fs-300` **14/20, the body default** · `--fs-400` 16/24 ·
  `--fs-500` 20/24. Weights are **400 / 500 / 600 only**. **Nothing smaller than `--fs-100`**: a
  9px label arrived with a sibling feature and sat below the scale.
- **No `opacity` on text.** It turns the colour you measured into one you didn't: a muted colour at
  0.75 opacity no longer clears 4.5:1. Use `--fg-muted` directly.
- Spacing is a 4px grid: `--s-050 100 200 300 400 600 800`. Nothing between the steps — if a gap wants
  10px it is 8 or 12.
- `--r-100` 3px (lozenges) · `--r-200` 6px (buttons, inputs, cards) · `--r-300` 8px (panels, trays) ·
  `--r-full`.
- **Two elevations only**: `--e-100` resting card, `--e-200` overlay and dragging card. Docked panels
  use a border, not a shadow. No ad-hoc `box-shadow`.
- Tabular numerals for anything in a column. `--font-mono` at `--fs-200` for ids, paths, branches,
  models.

---

## 3. Measure, don't eyeball

**A screenshot is not evidence.** Every visual defect found in this redesign looked like "a bit off" in
a screenshot and only became a bug when the DOM was asked for numbers: a sticky column header painting
over the first card's title read as *missing titles*; a priority icon taking a whole row read as
*loose spacing*; an avatar failing AA by 0.12 was invisible entirely. Ask the DOM.

Two techniques that work here, both learned the hard way:

- **Responsive: use an `<iframe>`, not a window resize.** Resizing the browser window in this
  environment leaves the layout viewport untouched — `innerWidth` does not change — so media queries
  never fire and you measure the desktop rules at every width without knowing it. An iframe has its own
  viewport, so `matchMedia` inside it is real. Check the boundary from both sides (901 and 899).
- **Overflow: compare `scrollWidth` to the viewport**, and remember that content inside a horizontal
  scrollport (the board) is *supposed* to extend past it. A 1px difference is usually the scrollbar,
  not a defect.
- **`getComputedStyle` lies while anything is transitioning.** `main` and `#sidebar` both animate, so
  once you toggle classes to force a state you are reading the animation, not the cascade — a computed
  `padding-left: 0px` was observed while every matching rule said `248px`. When you need to know *which
  rule wins*, walk `document.styleSheets` and collect every rule where `el.matches(r.selectorText)`,
  reporting `{selector, value, media, matchMedia(media).matches}`. Match against the **whole**
  `selectorText` — `split(',')[0]` silently drops comma lists. And take baselines from a **fresh page
  load**; a page you have already poked has transitions in flight and every reading is fiction.
- **Check the cascade, not just the specificity.** A media block placed *above* the base rule it needs
  to override loses on source order at equal specificity. This shipped once as a drawer that got its
  overlay but not its scrim — an overlay you cannot dismiss by clicking beside it, which measured as a
  pass on every metric except the one nobody thought to check.
- **Check tokens by their computed value, never by their text.** The balloon and the file view once
  computed `--accent` as `a pale accent erased it */ --c-neutral-bg: #F1F2F4`: a script copying tokens
  between pages read the tail of a comment (`/* was --accent: a pale accent erased it */`) as a
  declaration. Every textual check passed. `--accent:` was "declared", the swallowed `--c-neutral-bg:`
  still appeared as text, and `--accent: #0C66E4` was present in the balloon even though a later line
  overrode it. Only `getComputedStyle(document.documentElement).getPropertyValue('--accent')` showed the
  garbage, and only painting a button showed the result: white text on a transparent background, in
  the default theme. To compare pages, read every token's computed value on each page in each theme and
  diff it against `index.html`. To check a control, paint it and read its colours. Any tool that reads
  a token block must strip comments and take the **last** declaration of each name.
- **Never write a custom-property name followed by a colon inside a comment.** Write "was the accent",
  not "was --accent:". It is a trap for every tool that reads CSS as text, including a plain grep.

### Contrast

**Every colour pair must be measured before it is written down.** "It looks fine" is how a 4.38:1
avatar got recorded as checked; it failed AA by 0.12, invisible by eye.

- Text and lozenges: **≥ 4.5:1**. All current pairs measure 4.53 – 14.10.
- `--fg-muted` is the **floor for anything a person reads** — worst case 4.53:1 on `--surface-sunken`.
- **`--fg-disabled` on `--surface-sunken` is 2.88:1 and clears no threshold of any kind** — not text of
  any size, not an icon, not a border. Use it only where WCAG 1.4.3 exempts it: a genuinely inactive
  control. Empty states, placeholders and hints use `--fg-muted`.

---

## 4. Components

### Create's menu

**Create ▾** (#165; `createMenuItems`, `createMenuHtml` and `openCreateMenu` in `index.html`) opens
a menu under it, right-aligned with it, in the bar's menu shape (`--surface-overlay`, `--r-300`,
`--e-200`), built on each opening from where the person is. Its items, in this order, each only
when it applies:

1. **New task in ‹board›** while a board is shown or a task of one is open: the new-task dialog
   with that board fixed (its name as words, `.ns-fixed`, never a disabled select). It is the
   default: focused on opening, with an `Enter` `kbd` (not on a phone).
2. **Sub-task of #N** while a task is open: the same dialog in that task's board, its spec
   starting "Follow-up of #N (title)." The hub has no sub-task link; a gate holds only a draft.
3. **New task…**: the dialog with the board chooser opened (`showPicker`).
4. **New ‹board word›…**: the setup dialog (`projectSetupFlow`).
5. After a rule, the less-used creators already reachable elsewhere: today *Set up the PO of
   ‹board›…*, for a documents board without a PO.

Every name uses the board word (`nounText`). A row is a 28px tile, the name (`--fs-300`, 500)
and a line under it (`--fs-100`, `--fg-muted`). **A tile wears the colour of the tool where the
new thing lands** (*Tool identity*, #166): the task items `--tool-list`, New ‹board word›…
`--tool-board` with the board's own drawing (`toolIcon('board')`, the strip's), the glyph in
`--tool-ink` (4.7:1 or better in every theme; `tests/test_create_menu.py` reads 4.5 or
better), and `--c-neutral-bg`/`-fg` for the less-used ones. The items tell apart by drawing
and name; never a colour of another tool, never the accent. Keys: ArrowDown on Create opens it, arrows,
Home and End move (wrapping), Escape closes it and gives Create the focus back, Tab and a click
elsewhere close it. On a phone it spans the screen less the gutters and every row is
`--touch-min`.

### Button — four variants, no fifth

| Variant | Rest | Use |
|---|---|---|
| Primary | `--accent` fill | **One per surface.** Create, Start, Save. |
| Default | `--surface` + `--border-strong` | Everything else. |
| Subtle | transparent, `--fg-subtle` | Icon buttons, toolbar actions, close. |
| Danger | transparent, `--c-danger-fg`, `--c-danger-bg` on hover | Delete, End. **Never filled red at rest.** |

32px tall (compact 24px), `--r-200`, `--fs-300`/500.
Focus: `box-shadow: 0 0 0 2px var(--surface), 0 0 0 4px var(--focus-ring)`. Never `outline: none` alone.

### Lozenge — the workhorse

16px tall, `0 6px`, `--r-100`, `--fs-100`/600, uppercase, `letter-spacing: .05em`, `-bg` background
with `-fg` text, no border. **A lozenge never uses `--accent`.** One exception, approved as drawn (#343): the
**FROM THE INBOX** label (`.lz-inbox`) on a message opened from the Inbox is `--accent`/`--accent-fg`, so it
matches that message's accent ring, and it fades out with it.

**Maximum two lozenges on a card or row.** If a third wants in, something else must go.

### Card

`--surface`, `--r-200`, `--e-100`, **no border**. Hover raises to `--e-200`. Title clamps at **2 lines,
never 3**. A 2px left rail in `--run-working` appears **only** while an agent is working — nothing else
gets a rail.

Order, top to bottom: attention lozenge (only when present, and it goes **first**, above the title,
because it is the reason you would look at the card) → title → priority arrow + run chip + cost +
project → agents with models + elapsed.

The run chip on a card and a list row is the **task's state** (`taskState` / `taskStateChip`, #289):
an 8px dot and one word, from the facts the left list's dot reads. **Working** (`--run-working`, an
agent in a turn) · **Waiting on you** (`--c-warning-bold`; `--c-danger-bold` when blocked) ·
**Waiting on the PO** (`--c-neutral-bold`) · **Idle** (the idle ring; a command of its own running
keeps its own words, ED-212) · **Stopped** (`--run-off`, `--fg-muted` words; `--c-danger-bold` for an
agent gone). The word is `--fg-subtle` on `--surface`, 4.5:1 or better in every theme
(`tests/test_board_state_cdp.py` measures it). A column's header follows its count with what is
real, `--fs-200` `--fg-muted` (`.col-run`): "1 working · 2 waiting", always for In progress and In
review. **Running only** (`.colchip.runonly`, pressed in `--selected-bg`) keeps the Working and Idle
tasks only (a live task that waits is not running). A block shows over Working: blocked reads
**Waiting on you** even while its agent is in a turn. Running only is its own saved filter key
(`running`), apart from Live and History; while the board is in hand (a drag, the pointer on it) a
card it shows stays, so a Working/Waiting turn does not remount the board.

Cost is plain `--fs-100` `--fg-muted` text (`.ccost`), never a lozenge or a pill: dollars where a price
is known, else the tokens used (`1.4M tokens`, which is what a Codex task has), the split in its
tooltip; nothing while a task has used none.

The **change count** sits right after the cost in the same plain words (`.ccost.cchg`; on a list row
the row's `.row-cost-chip`): `+512 −4`, what a worktree task's branch has committed since it left
`main`, lines added and removed, the file count in its tooltip (`changesChipHtml` is the reference).
Nothing shows without a branch of its own, before the hub has counted it, or at `+0 −0` (merged, or
nothing committed yet). Never green and red: a size is not a verdict. The hub counts it per pair of
heads (the branch's, `main`'s) off the board's poll, so a new commit shows within about a minute.
From five digits up it reads in thousands (`+12.3k −123k`; the tooltip keeps the exact numbers).
The card's status line (`.crow1`) wraps rather than overflow: run, cost, count and points can
outgrow a 248px card.

### What a task does now and next (ED-507)

One line, from one function (`nowLine`; the state chip beside it is `nowState`), in three places:

- **The task's header** (`.dp-summary-phone`, every width): `Now … Next …` and how old that is, at the
  right (`.now-age`). Beside each other on a computer, Next under Now on a phone. It is a disclosure:
  opened, it shows the agent's plan, then What happened. The chip above says since when the task
  works, waits or is idle, or when it stopped or finished; without a time the hub saw, none is said.
- **A board card** (`.cnow`) and **a task in no project in the Projects panel** (`.ldp-now`): the
  first half only (`nowShort`), cut with `…`. Not in the List view or the task switcher.

What it says, the first that holds: an open ask of the person (`Waiting for your answer:`, with an
Answer link; "Waiting for you:" with Show when it is not a question), a wait for the PO; for a
working task its note (`brief.state`), its to-do list ("from its to-do list"), its last step ("no
note yet"), or "no note yet"; else a finished task's `Result`, or `Last` and what it did. Rules:

- Say where the words come from when they are not the agent's note. Never guess: a plan line is marked
  as current only when it equals `now`, or stands before the line that equals `next`.
- A working task's note or to-do item older than `NOW_OLD_S`, or from before it last began to work,
  gets a `?` and the warning colour on its age. A step taken since goes before such an item.
- A finished task keeps its `Result` until it writes a newer note or report (while it works
  again the line says what it does now, then the `Result` returns): an answer it gives
  after its report does not replace it.
- Only an ask of the person takes the warning pair (`--c-warning-bg`, `--c-warning-fg`), edge to edge
  of the header at every width. A wait for the PO does not.
- Rows never change height with the state. The disclosure stays in the page through updates
  (`topDraw`): open, at its place read, with its selection and focus.
- It is drawn from the list the page already reads: no poll of its own.

### Unread dot

A task's chat, or a project's PO chat, has something newer than **this viewer** last read: an 8px
`--r-full` dot in `--c-discovery-bold` ("new"), never the accent, before the task's number on a card
and a list row, and after the project's name in the project menu (`unreadDotHtml`). It is a dot
with words: `aria-label="New messages"` and a tooltip saying since when.

- **The read point is the catch-up line's** (`cd-chat-read:<room>` in the browser, per viewer):
  reading a chat to its end, or Mark read, clears the dot in every open copy of the page at once.
- **What counts:** anything in the chat that is not the person's own and not a landmark (a rotation,
  a restart line); in a one-agent chat, the agent's last words. The hub sends it as `newsAt`.
- **Nothing before this browser first showed dots is unread**, so the first load lights nothing.
- It is not attention: `Needs you` says something waits on the person; the dot only says something
  happened. It never adds to a count.

### Update chip and What's new (#339)

Updates do not use a banner, because a banner pushes the page down. They use three pieces (`static/whatsnew.js`, `static/whatsnew.css`):

- **The chip** (`.upd-dot`) is a 12px dot on the user button's top-right corner, `--c-discovery-bold` with a
  `2px solid var(--surface)` ring. It is placed absolutely, so the button keeps its size and place.
  It is a dot, not a number, so it never competes with the Inbox count. It is not amber, because an update
  does not need the person. `#me-btn`'s `aria-label` names the update.
- **The menu item** (`#me-whatsnew`, `.me-upd`) sits first in the lower group of `#me-menu`, above Send
  feedback. It has an 8px dot and an `Update available` tag in the discovery lozenge colours.
  Once the version is skipped it becomes `.quiet`: no dot, regular weight, and a muted `skipped` text.
  It stays reachable.
- **The dialog** (`#wn-dialog`) uses the Send feedback dialog's frame. It has a title, a muted sub line
  in dates or versions, never a hash, and the list in a sunken box that scrolls. The list is plain one-line
  rows, and clicking a row opens its full text. An amber wait note shows when agents are busy.
  The buttons are **Install now** (primary, focused), **Later**, and **Skip this version**, pushed right.
  Esc means Later. Task numbers and commit hashes never show in it.

Four signals must be legible **without hovering**: status, priority, assignees with their models, and
any attention state. Models are shortened on a card (`gpt-5.6-luna` → `luna`); the full string lives in
the issue view. Three or more agents show two, then `+1`.

### Task chip and card

A task named by its number in text — a chat balloon, the message box's preview, a spec or report, Your
asks, a file view's Markdown — is a **chip showing the number alone**: `#27` in the project shown,
`D-27` for another project's task (and as written when the text spelled the key out), `@codex #27`
when it names an agent. Nothing else is inline: the title, column and state are one click away.
`static/taskcard.js` (`TaskCard`) is the one implementation — `chipHtml` draws the chip, `init`
installs the card on a document, `refs` asks the hub (`/api/task/ref`) for pages without a board —
and every page loads it; no page has chip or card CSS of its own.

- **Chip:** inline-flex on the text's baseline, `0 var(--s-100)`, 16px line, `--surface-sunken` on a
  `--border`, `--r-100`, `--fs-200`/500, tabular numerals, `--hover` while hovered or open. A 6px dot
  before the number while the task runs (`--c-success-bold`) or waits for someone
  (`--c-warning-bold`); no dot otherwise. On a phone the chip keeps its size in the line and takes a
  finger's height through an invisible margin (the `::after` the `ref-chip` uses).
- **Card:** one line, `position: fixed` at z-index 1200, 4px under the chip and left-aligned with it
  (pushed in from the viewport's edges by 8px; above the chip when there is no room below), never
  moving the text — it overlaps whatever is under it. `--surface-overlay` on a `--border`, `--r-200`,
  `--e-200`, `var(--s-100) var(--s-200)`, `--fs-200` on a 20px line, `role="dialog"`. Its parts, in
  order, `--s-200` apart: the number (600) · the project in `--fg-muted` **only when it is not the
  one shown** (so a wrong match is visible) · the full title as a `--link` to the task (ellipsis
  past 720px, never wrapped) · the column and state (`In progress · running`) in `--fg-muted` · the
  agents (`claude · codex`). On a phone it wraps: number, project and state on the first line, the
  title under them on a full-width row at least `--touch-min` tall, `--fs-300`.
- **One click (a tap, or Enter) opens the card; the same again closes it.** Escape closes it and
  gives the chip the focus back; so does a press anywhere else, scrolling, a resize, or leaving the
  window. Only one card is open at a time.
- **A double click (or Enter on a chip whose card is open) opens the task,** the way a single click
  did before: in the dashboard the task panel, in a window of its own the dashboard on that task
  (the page passes `open` to `TaskCard.init`). The card's title does the same with one click, so a
  phone reaches the task in two taps. A click with a modifier is the link it always was.
- **Hover, on a computer only** (`(hover: hover) and (pointer: fine)`): the card after 500ms of
  rest, kept while the pointer is on the chip or the card, gone 300ms after it leaves; a click on
  the chip keeps it. Never over a card that was clicked open, so nothing flickers.
- **Left-bar task rows use the card on rest** (`TaskCard.anchors`, #201): a task number under a PO
  in the list has no tooltip; resting on it 500ms, or reaching it with the keyboard, opens the same
  card, and on a touch screen a long press (500ms) does. A click there stays navigation: it opens the
  task, never the card, and so does the card's title. The card stands **beside the list**, 8px off
  its edge with a notch at the row's middle (`.tc-beside`), never over the row and moving nothing in
  the list; where neither side has 240px (a phone's list) it goes under or over the number as a
  chip's. It is drawn from what the board holds, why the task needs you on a line of its own
  (`.tc-why`), and the list's redraw keeps it open, in place, on the number drawn again
  (`TaskCard.refresh`) while that task is still listed.
- **Which task:** a bare `#27` is read in the project of the chat it is in — or of the task a spec
  belongs to — and under a message from another project's PO (`pomsg`) in that project; `D-27` in
  any. A bare number **right after** a project's name — `Dock #27`, `Dock's #27`, `the Dock project's
  #27`, `in Dock: #27`, `Dock task #27`, `Dock released #27` (one word ending in -ed), `Dock v0.11.0
  (#27)`, `Dock v0.11.0 with #27` — is that project's when it has the task, else the chat's own
  (`TaskCard.refsIn`, as `task_numbers.read_project` reads it on the hub; names are the project's,
  its first word, and its PO chat's title). A project named **earlier** in the sentence never moves
  the number (`Answered Dock about #27` is the chat's own). The hub says whether the task is the
  project shown's (`inProject`): the chip writes `#27` for that and `D-27` otherwise, and the card
  names the project. When a project named earlier in the sentence has the number too, the number is
  **ambiguous**: the chip keeps the chat's own task and its card says so — `assumed Ensemble
  Dashboard` in the project's place (`.tc-assumed`, with a title saying why) — while the hub attaches
  no `[ref]` line for it.
- **Other ways a text names a task** (#202), all the same chip with the same card, read by the pages
  only (`refsIn(text, ctx, { rooms, words, titles })`; the hub's `[ref]` lines read numbers alone):
  a **room id** (`room-1a2b3c4d`) in prose or as a whole code span is the task's chip; `task 70`
  written as a word makes `70` the chip and leaves the word; a **code span that is exactly a
  reference** (`` `#201` ``, `` `ED-201` ``, `` `room-…` ``) is the chip (`TaskCard.codeRef`) — a colour
  (`#111`, `#000000`, any six digits) and a longer span stay code; `#140/#142` is a list of two,
  while `Documents/#30` is a path and a number starting with 0 (`S-03`) is no task.
- **A header's title:** after `task #200`, the italic title the hub writes (`task #200 *its title*`)
  goes with the chip as `a.task-title-ref`: `--link` text, underlined on hover, the same href and
  card as the chip.
- **A deleted task's room id** (the hub answers 404): the words as written, `--fg-muted` with a dotted
  underline (`.tc-gone`, no href, `role="button"`), no finger margin since it may wrap; a click or
  Enter opens a card saying `(deleted)` with no title link. A room id the hub has not answered yet
  stays the plain link it was.

### File link

A file an agent names in text — a balloon, a card, a comment, a report, a file view's Markdown — is
a link to the file view. `static/filelinks.js` (`FileLinks`) is the one place a page makes that link
(`FileLinks.href(path, {line, room, roomName, cwd})`) and asks whether the file is there; every page
loads it and calls `FileLinks.watch()` once. `file_refs.py` is the one place the hub decides which file
a written path means; no page and no endpoint has a resolver of its own. Agents write paths however
they like: nothing here asks them to write differently.

- **Where a path points** (`file_refs`, in this order): an absolute path (`C:\…`, `\\server\…`,
  `~/…`, `/…`) is that file; a relative one is tried under the link's cwd, then the chat's cwd, task
  folder, shared folder and each agent's cwd, then the project home, its Documents folder, its code
  folder (another task's files are reached through the project home); failing those, the file whose
  path ends with what was written (folders dropped; a `...` folder stands for any folders), the
  shallowest and then the newest. Each path is tried as written, then %-decoded, then without a `:12`
  or `#L12` line on its end. The walk for a name only goes through folders the hub may read
  (`workspace_access_ok`), walks at most 40,000 entries a request, and one folder is walked by one
  request at a time.
- **Not written yet:** a link whose file is not there is drawn in `--fg-muted` with a dotted underline
  and a chip after it — `not written yet`, `--fs-100`, `0 var(--s-100)`, a dashed
  `--border-strong`, `--r-100` — and the title "This file does not exist yet". It stays a link: it
  opens the panel below. The page asks once for all its links (`GET /api/files/check`, 80 a batch),
  paints a link it has asked about before at once (no flicker on a redraw), and asks again about
  the missing ones at most every 10 s, so the chip goes the moment the task writes the file. That
  recheck only looks where the path is written (`"tail": false`), never searches by name.
- **Where a click opens it** (#428): a plain click on a file link in a chat or a card (a path's
  picture counts as its link) on a computer with the dock opens the file as the Files tool does: a
  `file:<path>` panel at the right of the conversation (`wsPanelWhere`), the one already open revealed,
  at the link's line, in the task's Files when the link is in the task's chat in the middle, else in
  the project's. The page asks the hub where the file is (`/api/file/version`'s `path`), so a relative
  link opens where the viewer would; it asks before the click (pointer over, focus, button down) so the
  click decides at once, and a click before the answer is a new tab. Ctrl/⌘, Shift, Alt, a middle click, a phone, a popped-out window,
  a page without the dock, a folder, a file not written yet or not readable: a new tab, as before.
  The Files tool's own "Open in its own tab" stays a tab.
- **Missing panel** (the file view, when nothing is there): "<name> does not exist (yet)", the path
  the link holds, the files of that name (moved) and of a close name (renamed, or the same `#N` in front) as
  rows that open them, and a **Check again** button. When exactly one file has that name, the view
  opens it straight away with a note naming the path the link pointed at.
- **Reload this file** (the file view's header): an icon-only Default button (a circular arrow)
  right before Point, title "Reload this file · keeps your place and your comments". It redraws
  only the file in place — Markdown, text, code, HTML pages and pictures — never the page or its
  host: the scroll place, the view, unsent comments and a comment being written stay; a comment
  whose words are gone is listed as not found. The view asks for the file's version
  (`GET /api/file/version`: modification time and size, never the file) every 30 s; when it
  changed, one quiet line hangs under the header, "This file changed · Reload" (`--fs-200`,
  `--surface-sunken`, a `--border` bottom, 24px, the content moves down with it). The whole line
  reloads. With nothing in hand (no typed text, no comment box, idle 5 s, or the tab hidden) it
  reloads by itself, by the update reload's rule; never while typing.

### Avatar

20px, `--r-full`, **solid** fill from the agent tokens with light text. Solid fill is load-bearing, not
styling: it is what stops an avatar reading as a lozenge. Overlap −6px when stacked with a
`2px solid var(--surface)` ring.

### Tabs

A tab set is **fixed**: the same tabs, in the same order, with the same names, whatever state the
thing is in. The task panel is always `Activity · Changes · Workspace · Spec · Details`. What may change is the
pane behind a tab (a live session or a transcript under Activity; files, or "this task has no folder
yet", under Workspace) and which tab is selected by default. Never the set, the order or a label. A
tab that renames itself when a task starts is a quieter version of tabs that reorder.

A cut Dock panel tab or Workspace file tab shows its full name in a raised copy on hover or
keyboard focus. The copy grows to the left with its right edge fixed, so its × stays exactly at
the tab row's close position; one click there closes that tab. A neighbouring tab's × keeps its
own hit area even where the copy crosses it. The name, middle click, right click and drag still
act on the original tab.

**Each open file is a panel of the dock** (#150, the CEO's P105). Where the page has the dock (a
PO screen, an open task's: `pdPanelsOn()`), a file opened from a Workspace's tree is a closable
panel of its own (`file:<path>`, `wsPanelShow`), as IntelliJ's editor tabs are: its tab is the
file's readable name (see *Readable file names*), its tooltip the path (`pdTabTips`), its ⋯ holds *Show in the tree* and *Open in new
window* above Dock's own. The first file opens beside the conversation, at its right, while the row has room for
one more (`pdFits`: the dock's width less the strip, against what the row's panels need at the
least, `pdNeedW`; else it is a tab of the conversation's stack, since a row that overflows is
clipped, not scrolled); the next ones are tabs of the file panel last shown (`wsPanelWhere`); a
file already open comes to the front, never opens twice; a line asked for (a diff, a search hit) reloads its viewer at that line.
The panel is the path bar (where the file is, Show in the tree, Follow, History for a documents
project, ⧉ its own tab) over the viewer (`.wfp`); a file that is gone shows the note where the
viewer was, with **Close**. The Files pane keeps the tree alone (`.ws-panels`: no tab row, no
viewer), except the roadmap, which is no file: its own view and editor still open in the pane, as
its one tab. A file closes as any closable panel (× on its tab, a middle click, ⋯ › Close, Ctrl+F4)
and its tab goes from the Workspace's model (`wsPanelRemoved`); the Workspaces that have panels
are remembered per browser (`cd-ws-panels`) and a reload puts each file back in its kept place
(`pdRuntimeRestore`: Dock parks a panel a stored layout names until it is added; a file gone
meanwhile closes quietly). One panel per file on the page: a Workspace that opens a file another
Workspace shows reveals that panel. A file's panel may be a tab of the conversation's stack: only
the tools are kept out of the middle (`pdKeepMiddle`). The tab model (`v.tabs`) stays the source
of truth, so Recent, Go to file and Text search open through it unchanged.

**Without the dock** (it could not load, or a page with none) the tabs are in the pane, as
before: each open file a tab above the viewer, as in an editor; these come and go as files are
opened and closed, so the fixed-set rule does not apply to them. Their rules:

- **A file can leave Ensemble by dragging its row, tab or title.** The same applies to a Changes
  file row and a rendered chat path link. Chromium/Edge expose the real file through `DownloadURL`;
  every browser also exposes its hub URL and, for a small text file, its text. The tooltip must say
  the Safari/Firefox limitation honestly. Use the shared `static/filedrag.js` helper and its compact
  icon/name drag image. In a Dock tab, the small file icon is the external drag handle and the rest
  of the tab remains Dock's panel-move gesture. Do not make the viewer body draggable, because
  selecting its text must keep working. A documents project's file row remains an internal move source as well (`copyMove`),
  while folders remain internal-only.

- Opened from the tree, added at the end; a file already open is switched to, never opened twice.
  The row is never re-sorted.
- The one showing is `--surface` with the `--accent` underline; the rest sit on `--surface-sunken`
  in `--fg-muted`. A long name truncates; the full path is the tooltip **and** the breadcrumb under
  the row (see *Breadcrumb*), since a phone has no tooltip.
- Every tab shows its `×`; hover reveals nothing. A middle click also closes. By keyboard the row is
  one stop (roving `tabindex`): arrows, Home and End move, Enter or Space shows, Delete closes. Keys
  act only on a focused tab: no page-wide shortcuts.
- A tab keeps its place: its viewer stays loaded (hidden by `visibility`, never `display`, and never
  moved in the DOM), and reports its view, Wrap, marked lines and scroll so a reload restores them.
- A tab whose file has gone keeps its place and says so: struck-through name, "no longer exists" in
  its label, and a plain note with **Close tab** where the file was. Not red: nothing is broken.
- The row scrolls sideways within itself, never the page; on a phone each tab and its `×` are
  `--touch-min`.
- A Workspace (a project's or a task's) has no fixed tab: it opens on its tree and an empty pane.
  The roadmap's tab (see *Documents*) shows the roadmap's own view and editor where a viewer would
  be, and is never "no longer exists": not written yet, it offers to write it.
- **A file in a window of its own**: with the dock, the panel's View Mode › Window, also from the
  file row's menu (*Open in new window*, `wsRowMenu`) and the panel's ⋯; the window is Dock's,
  named after the file. Without the dock (#144, `wsOpenWindow`): the tab in front carries a monitor
  button before its `×` (`.wst-win`, the `×`'s box and colours; the dock's Window glyph, "Open in
  new window"), and Shift+Enter on a focused tab does the same. It opens the file view's page as a
  sized window without the browser's bars (960 × 820, no larger than the screen; each new one a
  step down and right of the window it is opened from), as the tab was left: view, Wrap, marked
  line, scroll. One window per file: asked for again, that window comes forward; other files get
  their own. A file row's menu offers it too: a right click on a file in any Workspace's tree
  (`wsRowMenu`: Open, Open in new window), and a documents project's row menu. Only the tab in
  front shows the button, so a row of tabs stays names and closes. **Not on a phone**: no button,
  no menu item; the path bar's link still opens a browser tab. A blocked window says so in a toast.

**A task in no project shows its files too** (#144). A task made without a project, a task brought
in from a terminal conversation and a past conversation (the Unassigned group) have one root: the
folder they run in, named **This task** or **This conversation** (`wsLoose`, `wsLooseFolder`), with
the same tree, viewer, Find and Changes. When there is nothing to show, one line says why (§5.5):
"No files in this task's folder yet.", "No files to show: this task's folder is no longer on the
hub.", "…has no folder.", or that it ran in a home folder or a whole drive, "too wide to show as its
own folder" (the hub's `folderWide`; it lists no such folder). A sentence in the tree
(`.wse.none`) wraps; it is never cut. Changes says the same way when the folder is only part of a
repository the hub does not read as a whole: "No changes to show: this folder is part of a larger
git checkout (name), which is not read from here." (`partOf` from `/api/git/roots`).

### Documents

The project's knowledge, in one place: the **first node of a project's Workspace tree**, above its
folders (`wsDocsNodeHtml` in `index.html` is the reference). It holds the roadmap, then the reports
and design notes its tasks put in its Documents folder and a code project's Markdown under `docs/`
in its checkout. There is no Documents panel and no Documents tab or list view: they split the
same thing in two (the CEO's P49). A task's Workspace has no such node.

- **A root heading like the others** (`.wse.wsroot.documents`, its kind word "documents"), **open by
  default**; opened or closed, it is remembered with the Workspace's tree.
- **The roadmap first**, in every state (loading, empty, listed): "Roadmap", when it was saved on
  the right (or "not written yet"), ROADMAP.md and the full time in its tooltip. It opens in a
  file tab like any document, and that tab shows the roadmap's own view and editor
  (`wsRoadmapPaint`, the one `#rm-panel`, parked by `rmPark` before a Workspace is rebuilt so a
  draft survives).
- **Then newest first**, by the file's time, in the order the hub sends. A row is a tree file row:
  the readable name (#447: the hub's `readable`, the Markdown heading or the page's title; else the
  title an old name gives, without `#12 ` and `.md`), with the file's real name under it in mono
  when the two differ (`wsNmHtml`, as in the tree); two rows of one title, a plan's page and its
  Markdown, show their extension (`Plan.html`, `Plan.md`); the task as a quiet `.wse-tag`: its
  reference (`ED-24`, the hub's `ref`, read only with the project's own key), else `#12`, or `docs`
  for the code's; the date where a file's size would be; its folder, task, full
  time and size are its tooltip. One click opens it in a tab. No links inside a row.
- **Empty says what would fill it** (§5.5): where tasks put documents and how they are named
  (`ED-12-short-title.html` for a page, `.md` for text, with the project's key). A
  capped list says where the rest are. Loading and unreadable are plain `.wse.none` rows.
- **Found like any file:** Go to file ranks the documents outside the folder it lists
  (`wsDocsFindPool`, named "Documents/…"), and Text search also searches the Documents folder when
  it is outside its root, merged with the documents first (`wsfMerge`). A query takes the tree's
  place as always.
- **Show in the tree** and Follow show a listed document on its row here, not in its folder.
- Read at most every 15 s while it is open or the find box is in use, one read at a time;
  rewritten only when it changes.
- **"Show task folders"** (one switch, remembered in the browser, shared with a documents project's
  Files panel): off, the tree leaves the tasks' folders out of the project's home. Go to file and
  Text search still look everywhere.
- An old link to a "documents" or "roadmap" project tab opens the Workspace.

The project **Changes** tab uses the same idea for code: uncommitted files on top only when there
are any, then **Landed on main**, a commit at a time (a merge counts as one), newest first: the
task's `.tno` link, the subject without `Merge #NN: `, when, then its files as the Changes rows
(the first 8, then "+N more"). A file opens that commit's diff, with line comments of its own.

### Readable file names (#447)

A file is shown as a person reads it (GitHub issue 79): its Markdown's first `# ` heading, its page's
`<title>`, else a document's name with spaces; code and config keep their names, and so does
everything inside a git checkout (not the projects folder's own backup repo). The hub works it out (`readable_names.py`); the page never guesses.
The drawing is `Documents/ED-447-readable-file-names/ED-447-readable-names-look.png`.

- **The tree** (`wsNmHtml`): the readable name in the row's type, and under it the real name in mono,
  `--fs-100`, `--fg-muted` (`--fg-subtle` on hover, since muted on `--hover` is under 4.5:1 in Light;
  inherited on a selected row). When they are the same, one line, as before. Folders too.
- **Documents** rows use the same two lines; **Recent** puts the name over the path (see each).
- **Tabs, file panels, their windows, the file header:** the readable name (`wsReadable`, from the
  `WS_NAMES` cache that folder listings and `/api/files/names` fill; keyed with the path's case on
  Linux, asked again once 30 s old so a saved heading shows, a listing read meanwhile winning). The tooltip, the path bar, the
  header's second line (`ED-24-retry.md · Markdown · 5 KB`), comments, drags and links keep the real
  name and path.
- **Rules:** tokens only, nothing under `--fs-100`, no opacity for the quiet line. The Files tree is not
  in the full-names-on-hover helper (§4 *The task list*): a cut name there ends in `…`; widen the
  column to read it.

### Changes: the files and the diff

A task's Changes (its branch against the line it left) and the project's are the same component
(#153, issue #4): the changed files on the left, the diff on the right, a splitter between them.
`tchMount` and `changesPanelHtml` in `index.html` are the reference.

- **Grouped by folder, by default.** The files are a tree (`chTree`, `chFilesHtml`): folders first,
  by name, then the files; a folder holding one folder and no file is one row (`static/dock/src`),
  never a chain of single rows. A folder row is `--fs-200`/600 with a `▾`/`▸` caret; a file row keeps
  its status lozenge and shows its **name**, the whole path in its tooltip. Each row ends in its
  lines, `+12 −3` (`.cnt`, `--fs-100` `--fg-muted`, tabular; the hub counts them per file with
  `git diff --numstat`; a binary file shows none); a folder's are its total. A level is a 14px step
  (`--d` on the row). In the project's Changes each group (Uncommitted, each commit's files) is its
  own tree, so a folder folded under one commit stays open under another. **Folders** (a small
  bordered button beside Refresh, pressed is `--selected-bg`) switches to the flat list, the whole
  paths in the hub's order, and back; the choice is remembered in the browser (`cd-ch-tree`).
  Folded folders are not remembered: a refresh opens the tree.
- **Keys:** one row is in the tab order (the file showing, else the first); ↑ ↓ Home End move along
  the rows showing, Enter or Space opens a file or folds a folder, → opens a folded folder, ← folds
  an open one. A folder folded or opened keeps the focus (`chListKey`, `chListFocus`).
- **Two panes and a splitter** (`chWireSplit`): the list's width is `--ch-w` on the grid, 300px by
  default, at least 180px and at most 60% of the panel. The splitter is a plain bar in Dock's look,
  not a dock inside the panel (that would be a second layout to save): 5px, `--surface-sunken` with
  a `--border` hairline, the accent while it is held, hovered or focused, `col-resize`; dragged with
  pointer capture, ← and → move it 16px, Home and End to the ends, a double click puts the default
  back. **One width for every Changes panel** (`cd-ch-w`), applied to each panel showing, a popped-out
  window's included. A `role="separator"` with `aria-valuenow`.
- **A narrow panel stacks them.** Under 680px of panel width (a tool open beside the conversation is
  about 500px) the files sit above the diff as before, with no splitter (`ch-narrow`, set from a
  ResizeObserver on the panel). On a phone the panel shows **one pane at a time**: the files, then
  the diff once a file is picked (`ch-show-diff`), with **‹ Files** at the start of the diff's bar
  (`.drv-back`, phone only) the way back; the pane not showing is `display: none` (no iframe here).


### Find in a Workspace

The box above a Workspace's tree (`.wsf` in `index.html`; `wsfMount` is the reference). It looks in the
Workspace's first root only: the task's folder in a task, the project's folder in a project.

- **Two modes, one box:** a `.seg` of **Files** (Go to file) and **Text** (Search in files). The
  placeholder says which, and where ("Go to file in this task"). Text adds two toggles, `Aa` (match
  case) and `.*` (regular expression): pressed is `--selected-bg`, as a selection. Files needs no
  options, so they are hidden there, not disabled.
- **Results take the tree's place** while there is a query, and the tree comes back when it is
  cleared. A text search widens the column to 40% for its lines.
- **Go to file:** the letters typed, in order, anywhere in the path (`wsptabs` finds
  `workspace_tabs.py`), best first: the file's own name, word starts and runs of letters count most.
  Each row is the name, then its folder in `--fg-muted`; the matched letters are `mark.match`
  (`--match-bg`). `name:120` opens at line 120. Go to file still names and matches files by their real
  path; matching the readable name too is #448's.
- **Search in files:** a heading per file (name, folder, count), then its lines: line number in the
  gutter's mono, the line from a little before its first match, every match `mark.match`. Leading
  indentation is dropped; a cut line shows `…`.
- **The line under the box always says what the results are** and, per §5.5, why there are fewer than
  everything: "The first 1,000 matches, in 8 files; more results not shown", files skipped as binary or
  over 2 MB, a search stopped at its deadline, a query too short, a regex that is not one. It is
  `--fg-muted`, never red: a bad regex is not broken, just not yet a regex.
- **Keys act on the focused box only:** arrows move the selected result (`--selected-bg`, kept in view),
  Enter opens it (in Text before the search has started, it searches now), Escape clears the query.
  With a mouse a click opens a result and keeps the typing; on a touch screen it does not hold the
  keyboard up over the file.
- **A result opens through the one tab path** (`wsOpenTabAt`), at its line. A text match is also
  marked in the file (`mark.fv-hit` in `fileview.html`: `--match-bg` with a `--match-fg` underline, so it
  still stands out on the marked line's wash).
- **Typing again cancels** the search in flight, in the page and on the hub. The query, mode and options
  are remembered per Workspace with its tabs.
- **Phone:** the box is in the tree's pane, which is the whole Workspace while it shows (§8.9); the
  field is `--fs-400` and `--touch-min` tall, every toggle and result row `--touch-min`, and a matching line
  wraps instead of cutting its match off at the edge.

### Recent files

The files shown in a Workspace, most recent first, closed tabs included (`wsRecentToggle` in
`index.html` is the reference). It is a list, not a find, but it lives in the same box so there is
one place to go to a file.

- **A third button in the find box's `.seg`:** Files · Text · **Recent**. Pressed, the list takes the
  tree's place and the field filters it ("Filter recent files"); a Go to file or text query waits
  untouched until Recent closes. It is not remembered across a reload; the list is.
- **Rows are Go to file's rows** (`wsGotoHtml`): the name, then its folder under its root in
  `--fg-muted`, the root's name in front when it is not the Workspace's first root, matched letters
  `mark.match`. **A filter narrows, it never reorders**: most recent stays first.
- **Every row reads its name first** (#447, as drawn, `.wsr.two`): the readable name, else the file's
  name, in the row's type, then under it the path as above, in mono `--fs-100` `--fg-muted`
  (`--fg-subtle` on hover, inherited when selected), matched letters marked. The filter reads the
  path only until #448.
- **It opens on the file shown before the one showing**, so the shortcut and Enter go back to it.
- **A recent file opens as it was left** (view, Wrap, marked line, scroll), through the one tab path
  (`wsOpenTabAt`): its tab if open, else a new tab with the state it last reported. Capped at 30,
  kept per Workspace with its tabs. A tab closed from "no longer exists" leaves the list.
- **Keys:** arrows and Enter as in find; Escape clears the filter, then closes Recent. The shortcut is
  **Alt+R (⌥R on a Mac)**, matched by `code` since ⌥R types ®, never with Ctrl (AltGr) or ⌘. It acts
  only while the Workspace pane has focus (the pane is `tabindex="-1"`, so a click anywhere in it
  counts) or its viewer does (`fv-key` from `fileview.html`). No page-wide shortcut. Ctrl/⌘+E was not
  used: browsers own it.
- The line under the box says how many, and "No recent file matches “x”" when a filter finds none.

### Breadcrumb

Where the file showing is: the bar under a Workspace's file tabs (`wsCrumbsHtml`).

- **Root name › folder › … › file**, in `--font-mono` at `--fs-200`; separators `›` in `--fg-muted`,
  not read aloud. The root and each folder is a Subtle button: a click shows that folder in the
  tree, opened. The file is plain `--fg`, weight 500, `aria-current`; its full path is its tooltip.
  A file in none of the Workspace's roots shows its whole path, with nothing to click.
- **Cut from the left:** a path too long keeps its end in view and scrolls sideways within itself (no
  scrollbar); a fade at the left edge (a mask, not a colour) says the start is cut.
- **Show in the tree** (target icon) opens the folders down to the file, marks it and scrolls the
  tree, and only the tree, to it. Marked is the tree's selection, `--selected-bg`: one row at a time,
  the revealed folder or else the file showing. From a click the find box clears to make way for the
  tree.
- **Follow** is a toggle (pressed is `--selected-bg`, as `.wsf-opt`): the tree follows the tab showing.
  It leaves a query alone and scrolls when the tree is back. Remembered per Workspace.
- Rewritten only when the path changes; a poll never replaces a crumb under the pointer.
- **Phone:** every crumb and button is `--touch-min`; the path swipes sideways within the bar.

### Point chip and card

In every chat balloon, including folded rows, `P23` uses the task chip and card
(`TaskCard`, with `PointRefs` matching and resolving points). The chip shows `P23`
alone, without a status dot. Its card shows the point's first line (up to 140
characters), stage and raised date; the text is the jump link used by Needs you.
The card names the project when it differs from the chat's. A tap opens the card;
only a mouse double click jumps directly. Keyboard Enter and the card link work
as for tasks. Use the same tokens, spacing and phone wrapping as task cards.

Bare mentions use the chat's project. An immediately preceding project name or
key (`Dock P23`, `DK P23`) selects that project without fallback. Unknown points,
duplicate numbers across the project's room ledgers, ambiguous project names,
and a weaker project mention with another matching point stay plain text. Code,
URLs, paths and parts of words never become chips. Read old closed points through
`/api/point/ref`; room polling's bounded point list is insufficient for lookup.

### Diff

A changed file in a Changes tab (the task's and the project's) reads as in an IDE. The reference is
`drShow` in `index.html`.

- **Highlighted by `static/hl.js`**, each run of changed lines twice over: as the new file (context and
  added lines) and as the old (context and removed lines), so a string opened on a context line keeps
  its colour on the added line under it.
- **Grounds:** `--diff-add-bg` and `--diff-del-bg` are the success and danger washes mixed with
  `--surface` by `--diff-wash`, set per theme to the strongest mix at which every code colour and
  `--fg-muted` keep 4.5:1 (7:1 in High contrast): Light 90%, Dark 60%, High contrast 65%, Dim, Paper
  and Fjord 100%. A theme added later measures its own. A full-strength wash failed Dark (4.1:1).
- **Gutter:** old and new line numbers side by side, drawn from `data-o` / `data-n` by `::before` and
  `::after`, never text. Its width follows the largest number (`--gw`).
- **A sign before each changed line** (`+`, `−`), drawn by `::before`: colour is never the only signal,
  and a copy of the code carries no signs.
- **Long lines wrap** within the diff; the page never scrolls sideways. Rows are laid out in chunks of
  500 with `content-visibility: auto`, so a 5,000-line diff opens at once.
- The file bar says what the diff is (path, `+N −N`, how to comment) and offers **Open file**, which
  opens it in a Workspace tab at its first changed line. `diff --git`/`index`/`---`/`+++` lines are not
  shown: the bar says it.
- **Unified or side by side** (#153): a `.seg` in the bar, **Unified | Side by side**, pressed is
  `--selected-bg`; the choice is remembered in the browser (`cd-diff-mode`, unified by default). Side
  by side (`drPairs`, `.drv.split`) is a display row (`.sr`) per pair: an old cell and a new cell, each
  a `.dr` of its own side with one line number (`::before` on the old side, `::after` on the new), a
  `--border` hairline between the halves. A run of removed lines faces the added ones line for line;
  the extra ones face an empty `--surface-sunken` cell; a context line is on both sides; a hunk header
  spans both (`.sr.full`). Highlighting, the selection bar and line comments work on either side: a
  comment on a removed line's cell says "removed line N" and its card sits under the display row,
  lined up with the old side's code. A drag down one column selects that column alone (the press
  puts `sel-old` / `sel-new` on `.drv`, which makes the other side's text `user-select: none` until
  the next press), so the highlight and Copy never interleave the two sides. **A panel under 900px
  wide shows unified** whatever the choice
  and hides the switch (a ResizeObserver on the box; the choice is kept, and side by side returns with
  the width), so a phone and a tool beside the conversation never get two cramped columns. Rows are
  in chunks of 500 both ways: the largest merge of the week (5,784 lines) paints in under 100 ms in
  either mode.

### Visuals fit their pane (#427)

A rendered page and a picture in the file view take the width of their pane (a side panel, a tab, a
window), between `--visual-min` (320px, the narrowest phone: a page laid out for a phone still reads,
and a phone of 360 to 430 never scrolls it sideways) and `--visual-max` (1600px: lines and drawings stop
stretching, the visual centred beyond it). Both are on `fileview.html`'s `:root`, and
`plan_picture.VISUAL_MIN` / `VISUAL_MAX` repeat them for the computed plan page (a test holds them equal).
Under the least the visual keeps it and scrolls sideways in `main`, never the page. A picture never
grows past its own width (`--img-w`, set on load). It follows a resize at once, with no script for a
page and CSS alone for a picture at 100%. Markdown keeps its reading column (820px) and code its editor.
A drawing page is fluid itself: no fixed page width, `min-width` and `max-width` with the same bounds,
SVG by `viewBox` at `width: 100%`. The person gets the page itself, never a PNG of it.

### Panel zoom (#423)

A file or a diff zooms on its own, while the chat, the bars and the browser keep their size. One
implementation, `static/panelzoom.js` (`PanelZoom`), used by the file view (`fvz*` in `fileview.html`)
and the diff (`drZoom*` in `index.html`).

- **The control:** − 100% + in a `.seg` (`PanelZoom.html()`): in the file view's header right before
  Reload (`#fv-zoom`), in the diff's bar right before Unified | Side by side. The % is pressed
  (`aria-pressed`, `--selected-bg`) while the level is not 100%, and a click on it goes back to 100%;
  − and + are `--fg-disabled` at the ends. Hidden where the browser has its own zoom (a PDF) and where
  nothing is shown (a folder, a missing or binary file).
- **The steps are the browser's:** 50 67 75 80 90 100 110 125 150 175 200 250 300.
- **Also:** Ctrl/⌘ + wheel over the content (a trackpad pinch arrives as that too), Ctrl/⌘ + = − 0 with
  the focus in it (a click in the file focuses `main`, a click in a diff its box, kept through a redraw), two fingers on a
  touch screen (the content has `touch-action: pan-x pan-y`, the move is stopped there, the level
  follows the fingers and snaps to the nearest step). On the bars, in a field (`PanelZoom.editing`), a
  comment being written, the comment tray or layer and a menu, the browser's own zoom is untouched.
- **What zooms:** code, text and formatted JSON the `.code` box (gutter included); a CSV its table;
  Markdown the `.md` text, which rewraps; a rendered page its frame's `body` (not its root, which holds
  the comment layer); a picture its width, its 100% fit (the pane between the visual bounds, #427) × the level, the pane (which keeps its width) scrolling it sideways; a diff
  its `.drv` (the bar and the comment tray stay at 100%).
- **What it keeps:** the element under the pointer (or the first lines showing, for a button or a key)
  stays where it is (`PanelZoom.keep`). The level is kept per kind on this device (`localStorage`
  `cd-zoom`: `page`, `md`, `code`, `img`, `diff`; 100% is no key), so every Markdown file opens at the
  Markdown level, and it survives a Reload, a view switch and a mode switch.
- **Code that maps a pointer to the content** multiplies the content's own lengths by
  `currentCSSZoom` (the code gutter's click does).
- **Phone (touch, ≤ 520px):** the file view's header keeps Back (shown as ‹ alone), the name, the zoom
  (44px buttons) and ⋯ (`#out-menu`, aria-label More). ⋯ holds the rest in groups split by `.out-sep`:
  the views (`menuitemradio`, ✓ on the one showing) and Wrap long lines (`menuitemcheckbox`); then
  Reload, Point (`menuitemcheckbox`), Comment and Raw; then Download, Copy and Share.

### Line comments

Comments on a diff's lines reach the task's owner. They are the chat's review comments, not a second
mechanism: the same store (`static/comments.js`: one stored entry per comment, kept until the hub has
them), the same tray, the same `## Review comments (N)` message.

- **Start:** a click on a line number, or a selection across lines (followed through
  `selectionchange`). On a touch screen a tap anywhere on a line. **Range:** Shift-click, or on a touch
  screen a second tap, while a new comment is open. The lines under it take `--selected-bg` in the
  gutter and a 2px `--accent` inset: selection, as §1 allows.
- **The comment box opens under the last line**, not as a popover, with **Open at line N**, Cancel and
  Add comment. Ctrl/⌘+Enter adds, Escape cancels.
- **A comment shows under its line** as a card lined up with the code: `Not sent` (warning lozenge:
  it needs Submit) with Edit and Remove, or `Sent` (neutral lozenge) with when, and no controls. A diff
  that changed since keeps a comment under the same code nearby, else lists it above the diff under
  "On lines no longer in this diff". Nothing is lost silently.
- **The tray** is docked under the diff (`.cmt-tray`): count, Submit (primary), Copy, Clear, the unsent
  comments, and a line saying why Submit is off (a task that is not running) or why a send failed. A
  project's tray also picks the task chat. Submit sends one message, marks what went sent, and leaves a
  comment added or edited meanwhile unsent. A send carries a key made from the comments as they read
  (`drKey`), and the hub posts a key once, so two tabs or a retry never deliver the same comments
  twice; where the browser has a lock (https, localhost) a second tab also waits and sends nothing.
- **The file view's tray** (`#cmt-tray` in `fileview.html`, #297, #414) says where its comments go
  in a **Send to** chooser grouped by `<optgroup>`: the PO chat it was opened from (the thread it was
  opened from first, marked "opened here", then "· main chat"), `Task`, "(Other) threads of <PO>,
  latest first" (five at most, plus the one last sent to), then under a rule `+ New thread ·
  “<file>”`. A place is `Thread · <title>`, `<PO> · main chat`, a task's name. **The button names
  the kind of place** (Send to thread / main chat / task / new thread), never the place, so it is
  never cut off; its tooltip names the place. A thread closed or deleted since says so in an amber
  line (`.cmt-dest-gone`: `--c-warning-bg`/`--c-warning-fg`) and its main chat stands in; a new thread
  says what it will be called in a muted line (`.cmt-dest-hint`). The place picked is kept with the
  comments across a reload and forgotten when the tray empties; the last-used thread is never the
  default, only first in its list. **In a dock file panel** (#429) the default is the conversation
  on screen beside it (the Send box's chat, else the thread in place or main chat of the PO's tab),
  and it follows that conversation until a place is picked by hand in the panel; that pick lasts
  while the panel does and is not kept per file.
- **Phone:** every diff line is `--touch-min` tall, since a tap on it starts a comment (a line that
  wraps is taller anyway); comment cards span the width, every control is `--touch-min`, the comment
  field is `--fs-400`.

### Points

Every message the person sends an agent is a point (`P12`) the hub keeps until they acknowledge its
answer (`points.py`), or until it closes by itself. The chat shows it; `session.html`'s
`pointBarHtml` and `pointsListHtml` are the reference. It is information for the person, not an
alarm: **no colour of its own, never in the task list's Needs you group.**

- **The list is "Needs you"** (#209): only what waits on the person, in three groups, newest first:
  **Decisions** (the PO's open question cards, `asks.decisions`: a card asked again keeps only its
  newest; one older than three days that the person wrote past goes under *Older questions*),
  **To try** (an answer whose words ask them to try or check something, `points.asks_action`),
  **New answers** (an answer not seen yet). Then three folds, closed until opened (`PT_FOLDS`,
  `.pt-fold-sum` buttons with a `▸`/`▾` glyph and the count): **Older questions**, **With the PO**
  (open and in progress: they wait on the agent, not the person) and **Closed** (with **Reopen**).
  The ids (`P12`), endpoints and `[point P12]` lines keep "point".
- **Seen closes an answer by itself** (`points.py` "Needs you" section): an answer on screen
  (page in front, at least min(120px, half of it) for one second) or opened from a link is marked
  seen (`POST /api/room/points/seen`, `how: screen|link`, kept per answer so a newer one is unseen
  again); the person's next message in the chat closes it as *seen*. A later ask naming the same
  task closes it as *superseded*; once per ledger, an answer older than three days and than their
  latest message closed as *closed as old* (answers above the chat's read mark start seen). The
  thumbs up still closes one at once; a send taken back takes back what it closed.
- **The line** (`#points-line`) sits under the ask line, in its look (`--surface`, `--border`,
  `--r-200`, `--fs-200`, `--fg-muted`): "Needs you: 1 decision · 2 to try · 3 new answers", or
  "Nothing waits on you" when only folds are left. Hidden when there is nothing at all. It is a
  disclosure button (`aria-expanded`, a `▸`/`▾` glyph) that opens a compact list under it, at most
  40% of the height, scrolling within itself.
- **A question's row:** its first line as the link to the card (`part=ask:<n>`, landing on the ask),
  its task, its age. While the hub still reads the cards (in the background) the group says
  "Reading the question cards…".
- **A list row:** the id in `--font-mono`, its first words (`--fg`, one line, cut with `…`, the
  whole text its tooltip), its age ("12m", patched in place, never a redraw), its state in words,
  "your message ↑" and "answer ↓" as links (`--link`), and its one click: **👍 Ack** for an answer,
  **Drop** for one still waiting.
  **The answer's own words show under the ask** (`.pt-said`, `--fg-muted`: the hub's `said`, the
  `Re Pn:` paragraph of the answer, else its first words, else an answer by doing's summary), so
  the ask reads with its answer without a jump (#146). A delivered ask has **Comment** beside its
  👍: it puts a new ask in the box, linked to the answer; sent, the hub reads the link and closes the
  ask as *followed up*. Nothing is posted by the click.
- **A follow-up closes an ask** (`points.py`, #146, issue #3): a comment on a passage of an answer,
  or a message linking or quoting one, makes the answered ask *followed up* (`followedBy`), the new
  ask its child (`replyTo`), down the chain. No thumbs up is owed; Ack and Reopen still work. The
  thread reads as quiet `.pt-thread` chips, "follow-up to P108 ↑" (linked to P108's answer) and
  "followed up by P109 ↓" (linked to the follow-up); a followed-up ask is closed and not listed,
  except as the root of a thread that still waits.
- **A link lands on the passage, not the balloon** (`gotoMsg(mid, part)`, `partOf`): "answer ↓" and
  "plan ↓" carry `re:P12` and mark the block starting "Re P12"; "your message ↑" carries `pt:P12`
  and marks the numbered item holding that ask's chip; a quote (`q:…`) marks its words. Only when
  the balloon has no such passage is the balloon itself marked. The mark is the landing mark
  (`.landed`: the drop-target treatment, fading), on the passage. A link from an ask carries `&part=`
  and can be copied as such; the balloon's own **Copy link** names the balloon. A comment on a
  *plan* balloon only links the thread: the ask stays in progress until its delivery.
- **A message opened from the Inbox is marked whole** (#343, P317): every Inbox link carries a part
  starting `inbox` (`inbox`, or `inbox,ask:0`), which every hop of a landing keeps. The chat puts the
  balloon's top 72px under its top (48 on a phone), marks the whole balloon `.ibx-landed` (an inset 2px
  `--accent` ring on `--selected-bg`, full strength, then a fade of min(1 s, 30%)) with the **FROM THE
  INBOX** lozenge after its time, gives it `aria-current="location"` and the focus, and drops it all
  the Inbox highlight setting after it landed (Settings › Appearance › Inbox, 1–30 s, default 3.5).
  The Inbox row gets no mark. Other links keep `.landed` on the passage.
- **The bar under a balloon** (`.pt-bar`, a hairline `--border` above it): on the person's balloon
  each point and where it stands ("P12 · waiting for an answer", "P12 · answered ↓" linked to the
  answer, "acknowledged", "dropped") with Drop or Reopen; on the agent's, "answers P12 ↑" linked to
  the person's balloon and 👍 Ack while it is not acknowledged. The one word that draws the eye is
  "answered", in `--fg` at weight 600: it waits for the person. On the person's balloon (`--hover`)
  the bar's words are `--fg-subtle` and its links `--fg` underlined: `--fg-muted` and `--link` there
  fall under 4.5:1 in Light.
- **Controls are Subtle buttons** (transparent, `--fg-subtle`, 24px, `--hover`, the focus ring),
  every one with its words in `aria-label`: an Ack types nothing into the agent, and says so in its
  tooltip. A balloon has no answer buttons of its own beyond 👍 Ack.
- **Done and Go ahead are two reactions, never balloon buttons** (P228, GitHub issue 28; #272's
  footer buttons are gone): the selection bar (`static/selbar.js`, #258) offers seven reactions in
  one row, 👍 👎 ❓ 🤔 **✅ Done: I did it, nothing to start**, **🚀 Go ahead: do this**, ❤️, each
  sent at once as a review comment on the selected words and shown as a chip on the balloon. On a
  phone the row sits under Comment and Copy, `justify-content: space-between`, every reaction a
  `--touch-min` target. A ✅ sent before the split (`✅ Done / go ahead`, `SelBar.CHIPS`) still
  reads back as a ✅ chip but is never offered. Older answers keep their chip ("approved: go
  ahead", "done").
- **Never folded:** a balloon holding an open point or an unacknowledged answer is drawn in full
  whatever would fold it (age, its task's row, a Team activity gap), and the catch-up line names
  "N new answers to your asks" (only answers that still need the person) first.
- **Team activity** (#146): over a transcript the hub types into, the chat shows the person only
  what is theirs (`forCeo`: their messages, the answers to them, a `Re Pn:` or `To <name>:` /
  `For you:` paragraph wherever it is, a decision, a message to them, a PO-to-PO message naming
  them). **Folded only when plainly the team's** (#160, GitHub issue 5): an agent's words after a
  hub line stay in view when they answer or name an open ask (`Re P77,` anywhere, not quoted;
  `P232` while open, in progress or unacknowledged), leave the person something ("waiting for
  you", "you asked", "your pick", their name as a word), ask a decision of them or a hub restart,
  or say something is live, blocked or failed (`ceoWhy`); a negated one ("nothing needs you",
  "not blocked") does not count, and a note that opens "Nothing new" / "No action needed" folds
  unless it answers them. When unsure, show.
  Every run of the rest, hub lines and the PO's notes on them alike, is **one row**
  (`.msg-fold.gap`, the hub row's look: `--surface-sunken`, a 1px left rule, no colour): "Team
  activity · 14 messages · 10:05–11:30 · 5 progress checks, 3 reports, 4 PO notes". A click opens
  it in place (its row stays above, `aria-expanded`), as a task's group row does; a balloon link
  into a closed gap opens it. The bar (`#chatbar`) says what is behind the lines ("… 86 team
  messages behind 8 lines"). **A gap names the asks inside it**: "2 name your asks: P231, P245"
  (`.gasks`, after the count, `--fg` at 600 as the asks' "answered", cut last; also in its tooltip;
  the hub's reminder of open asks is not counted). The bar's one button, **Team activity** (`#team-all`, pressed =
  `--selected-bg`), shows everything in place as before. It replaced
  "Just us", which still drew ~600 rows between the CEO's ~105 balloons over three days (measured in
  the #146 report). Never interleave hub rows between the person's balloons in the default view.
  **That default is the PO chat's** (a threaded room), one choice for every PO chat per browser
  (`cd-chat-team`). **A task's chat opens with Team activity shown** (#466, GitHub issue 85): its
  conversation is mostly that traffic. The person can fold it; the fold is kept for that task in
  this browser (`cd-chat-team:<room>`, `0`; shown again removes the key), over a new message and a
  reload (`teamAllRead`, `teamAllStore` in `session.html`; `tests/test_task_team_open_cdp.py`).
- **Outside the chat:** the task card (`.cpts`, beside the cost), the PO's header and its list row say
  "1 decision · 2 new" in `--fg-muted` words (`pointsCountText`), the tooltip in full ("Needs you:
  …"); nothing when nothing waits on the person. No lozenge: a card keeps
  its two.
- **The Needs you panel** of a PO screen (see *Panels*; `pdPointsHtml` in `index.html` is the
  reference) is the same list with room of its own, the same groups and folds (`PD_PT_FOLDS`,
  `.pdp-fold`): the summary line in `--fg-subtle`, then a row a point: id and first words (two
  lines, `--fs-300`), then state, age, both links and the one click.
  The chat tells its host every change (`pointsTell`, with each point's words as the chat cuts
  them). While the panel is on screen the chat's own line steps aside (the frame carries
  `data-points-elsewhere`); hidden, the line comes back. An arrow brings the PO chat panel forward
  and lands on the balloon as the chat's own arrows do (`gotoMsg`); Ack and Drop post once and hand
  the hub's answer to the chat, so both show the same state at once. The panel's tab carries the
  count (decisions + to try + new answers) as quiet words (`.dk-badge`, `--fg-muted`), never a badge colour.
- **Phone:** the summary, every control and every link are `--touch-min`.

### Panels

**A task in no project has no Board** (ED-507): not in the computer's tools, not in a phone's tabs
(`taskNoProject`). An open Board closes there and is back where it was in a project; a Board in its
own window stays.

**Layout A, step 3 (#125): the tool strip.** On a desktop the dock is the conversation in the
middle and a **44px strip at the right edge** holding the tools, in this order: **Needs you ·
Changes · Files · Board · Spec** (`PD_TOOLS`; Files is the panel `workspace`, Spec is `spec`: a
task's Spec with its Details under it). Each is an icon button (`PD_ICON`, from `toolIcon`, in its
tool's colour: see *Tool identity* in §2) whose name is its tooltip and `aria-label`; a count sits on the icon's top right
corner (`setBadge`: Needs you's decisions, answers to try and new answers; Changes' uncommitted files on a PO screen, the branch's
lines added on a task, short: `+512`, `+1.7k`, the exact numbers in its tooltip). A click opens a
tool **beside** the conversation, which narrows (`stripOpen: 'beside'`: nothing is covered, no
shadow); a second click, its slide-in control or Esc puts it back; one is open at a time; hovering
opens nothing (`stripHover: false`). **A click or focus elsewhere in the page puts it back too**
(Dock v0.5.1, IntelliJ's Dock Unpinned and Undock), a click in the conversation included: Dock
v0.14.1 sees focus move into a frame (its ⋯ menu open, the first click closes only the menu). A press
Dock cannot see (the chat's frame had focus already, or the window was not active) is told to the
page by `session.html` (`chat-clicked`), and `pdChatClicked` calls Dock's `closeFly()`. It stays out while it is used: typing in it, its ⋯ menu, a dialog or context menu it
opened (`modalSelector`), its own frames (the file view), Needs you's arrow, and when the browser
window loses focus. **A tool that should stay open is pinned** (⋯ › View Mode › Dock Pinned); a
Float stays too. Its width is its own (`pdToolSize`): Needs you 400, Spec 480,
Changes, Files and the Board 60% of what the list and the strip leave (480 to 760, the conversation
keeping at least 360). **The open tool is remembered per browser** (`cd-tool-open`) and opens
again after a reload; the middle changing conversation by code (not a click in the list) leaves
it out. A tool's title bar
(Dock v0.5.0, IntelliJ's; each View Mode item's tooltip says what it does) is its tab, **⋯** and **−**: ⋯ holds View Mode (Dock Pinned docks it
beside the conversation, Dock Unpinned, Undock, Float, Window pops it out), Move To (the side it
is on; only this changes a side), Maximise and Hide; − slides it back in. **A tool keeps its strip
button, shown active, in Window, Float and Dock Pinned as well as the two unpinned modes** (Dock
v0.14.0); the button focuses or reopens its Window, raises its Float, and focuses (or hides an
already-focused) Dock Pinned panel. Closing a tool's window hides it in Window mode; its retained
strip button or Panels reopens a window.
The window's own ⋯ offers View Mode to dock it back, Move To, Take Screenshot and Hide;
its − hides it too. Take Screenshot uses the browser's share-this-tab prompt where supported.
Split and maximise work as the library's. **The
conversation has the same title bar** (#148): its Chat tab, ⋯ with View Mode (Dock Pinned, Float,
Window: no strip for it), Take Screenshot, Maximise and Hide, and − (minimise); its window's ⋯
offers View Mode back, Take Screenshot and Hide. **It cannot be moved to a side** (`can` refuses
`move`: it is the dock's `fill`, and Move To would leave the middle empty with no way back but
Reset layout), and a tool dropped into its stack goes beside it (`pdKeepMiddle`). **Its window
holds the open task** (`pdPlaceTask` adopts `#detail-panel` into that document: the task's header,
action bar and chat, which reloads there as the library says of a popped-out panel) and is named
after it ("#12 The title · Project", `pdChatTitle`, kept in step by `pdSyncTitles` through Dock's `setTitle` (v0.11.0), so its tab, title bar, Panels row and window title all follow); with no task
open it holds the PO's chat (`iframe.pd-own`). × in the window closes the task and the PO's chat
takes its place; a row clicked in the list puts the task there. Closing the window hides the panel
(the task waits, parked); its former place or Panels reopens the window. The page's body classes
are copied into every panel window by the library (`bodyAttrs: ['class']`, Dock v0.11.0), so rules keyed on `body.dp-docked` and
`body.mid` hold there. There is no ⧉ Pop out, no `session.html` window and no ⧉ Dock any more:
the panel's View Mode is the one way out and back. **The task's actions are in the panel's ⋯**
(#150, Dock v0.10.0's app items, need 14): the conversation panel's `menuItems` hook
(`pdMenuItems`) gives Dock the open task's action model (the same groups as a list row's,
`static/actions.js`), drawn above Dock's own items with the model's separators, wherever the menu
is: docked, floating, in the panel's own window, and on a phone's tab row (where it is the ⋯'s only
content besides Take Screenshot: `pdPlaceTask` redraws the row when the task comes or goes). A pick
runs the page's handler through a stand-in button with the item's class and data (`pdRunAction`);
Terminal colours opens its picker under the panel's ⋯, in that ⋯'s window. The bar under the task's
name keeps the primary alone (`actionBarHtml(model, { menu: false })`); its More ⋯ returns only
when the dock could not load. **As many chats as you like** (#150, the CEO's P110): a task's chat
opens as a closable panel of its own (`chat:<room>`, `pdChatOpen`; its tab "#12 The title",
`pdRowTitle`), beside the conversation at its right, then beside the chat panel last shown, while the row
has room for one more (`pdFits` again), else a tab of that panel's stack, from
*Open in new panel* (the action model's first group, offered where the page has the panels,
`env.panels`: in the middle's ⋯, where it moves the task out of the middle, so there is one chat
per task on the page; a plain click on a panelled task's row reveals its panel instead of taking
the middle), from a **Ctrl/⌘ click** or a **middle click** on a task's row (`pdRowPanel`; a
session with no room opens as a click does), and from a task link (`runTaskAction('panel')`). Its
⋯ holds the task's actions as the middle's does (`pdChatMenuItems`, without Open in new panel;
its terminal items act on its own frame; *Show in Workspace* brings the task back to the middle,
where its tools are, its panel closing, and its Files tool comes out: `openWorkspaceTab`); its
chat is `session.html` embedded, which
listens (`chatListen`, `docs/changes.md`): it reads its room when the hub names it, at most every
2 s while nobody types in it (`data-chat-slow`) and every 60 s while it is off screen
(behind a tab, parked, hidden: the host's classes on the frame's ancestors, `chatOffScreen`),
at once when it comes back or into focus; the middle's own chat at most once a
second (after a quiet time one more reading may come 0.5 s after the first). While the
live line is down they ask every 10, 60 and 2 s. The
rooms open are remembered per browser (`cd-chat-panels`) and come back in their kept places
after a reload (`pdRuntimeRestore`; a room no longer listed, or the task in the middle, is
dropped; a runtime panel that came back in front of the conversation's stack goes behind the
tab the person left in front, a tool or the conversation). The PO's chat, out of sight while a
task is in the middle, is told it is shown when the task leaves (`pdWakeChat`), so it catches up
at once rather than at its next 30 s tick. File and chat panels are the runtime panels (`PD.rt`; `pdMinOf` their least size:
a chat the conversation's, a file 280 × 160, a thread 300 × 160); `dock-removed` disposes them (`pdRuntimeRemoved`).
**A thread of the PO chat shows in place or as a tab** (#393, P391; it was one thread panel,
`thread:po`, from #236). A plain click on a thread (a thread line in the chat, thread ▾, an Inbox card,
a balloon link) shows it **in place**: over the conversation in the project's tab (`PD.thrIn`,
`pdThreadPanel`; `div.pd-thread-in` in the `po-chat` panel, shown only while its own PO chat is the one
on screen there, `pdThreadInShown`), named in the bar's thread ▾. Main conversation in thread ▾ goes back
(the chat is told, `thread-closed`). **Ctrl/⌘ or a middle click opens it as a tab of its own**
(`pdThreadTab`; `thread:<room>:<thread>`, kind `thread` in `PD.rt`) after the last tab of the project's
stack, like a task's, named after the thread, closable, draggable beside the conversation like any tab;
the thread tabs come back after a reload (`cd-thread-tabs`) and are put away and brought back with
their project (`static/workspace.js`, kind `thread`). The chat's page asks the host when a thread
opens (`sideOpen` → `pdThreadPanel`, synchronous; a trusted Ctrl/⌘/middle press just before asks for a
tab, `SIDE_CLICK`) and shows the thread itself (#234's side column, or over the chat with Back) when
the host says no: a phone (narrow dock), no panels, a popped-out or hidden PO chat. **Each project
comes back at its last thread**: another PO shown, the one in place goes quietly (its chat keeps it,
`TS_KEY`) and the chat now shown brings its own back (`thread-again`). **The Send box follows it**:
a thread shown in place has the box (picked, the project shown again, a task closed, the project's
tab clicked: `wcPanelTarget('po-chat')`), and so does a thread tab brought to the front. Its frame is
`iframe.po-thread`, never `.dp-session` / `.po-session`, so a balloon link (`sendGotoMsg`) goes to
the chat, which opens the thread here.
**Make thread… (#452)**: a main-chat balloon of a PO chat has a third header action, `button.mk-thread`, in
Reply in thread's look (shown on hover/focus, always on a coarse pointer). It opens `aside#mk-side`, laid
out like `#thr-side` (a column beside the chat; `.layer` over it on `TS_NARROW`, with Back): a
`--surface-sunken` summary band (`.mk-note`, what the hub ticked and why), "Show an hour earlier · from
HH:MM" (`.mk-wider`), the rows (`ul.mk-pick`, a real checkbox in a label; ticked `--selected-bg`; the
reason as a `--c-progress-bg/-fg` lozenge, the message it was opened on as an uppercase "From here"
`--c-discovery-bg/-fg` lozenge; a card and the PO's words before it are one row), and a foot with the
title field, Cancel (subtle) and the primary "Make thread · N messages". Rows a busy window leaves out
are said (`.mk-cut`). After it, the main chat shows one `.rot-line.mk-moved` ("N messages moved to
thread ‹title›", the title a `.thr-open`, then a link-styled `.mk-undo` for 10 minutes), and the thread
opens on a centred muted `.mk-made` line ("Made from N messages of the main chat · HH:MM").
On a phone both are tabs of the one column, as everything is. **Still interim**: the PO's two (Switch agent, the PO's task) wait in
its header's ⋯, marked `data-interim="dock-menu"`, until they follow the same hook. The Board's own **⤢** (`.pd-board-max`, beside its view
switch) takes the whole width and gives it back. **No Panels ▾ on a computer** (#386; it was
there from #143 to #386): every panel is reached from its strip button and from the **tail of every ⋯**
of both docks (`pdCommonItems`, `pdWithCommon`): a chat or file panel's **Pin** checkbox, each panel
whose window is closed ("*Name*: window closed" ▸ Open its window again / Bring back here), **Show
*Name*** for a hidden panel, the list dock's **Inbox** (and **Tasks** on a test page with
`ensListDocked`), then **Reset layout**. Panels ▾ stays on a phone, where the narrow dock hides panels.
**A popped-out window outlives a reload** (#204, P170; Dock's own since v0.22.0, #205): Dock keeps its windows while the page is leaving and the reloaded page adopts them (`popAdoptTimeout`, 10 min: a hub restart can take minutes); Ensemble only keeps each window's file and scroll (`pdPopKeep` on `pagehide`, sessionStorage `cd-pop-keep`) and puts them back on Dock's `pop-adopt` event (`pdOnAdopt`). The panel stays in its window with its file, scroll and place, and there is **no notice** (`popLostNotice: 'quiet'`). A window closed meanwhile leaves its panel out with a quiet mark: Dock's muted ring on its strip button (`.dk-out-lost`, `isOutLost`) and the ⋯ tail's "*Name*: window closed" row (a phone's Panels ▾ keeps its `.pd-out-closed` ring), with Open its window again and Bring back here. The layout is kept under `cd-tool-strip` (the old `cd-po-dock` is not
read). An open task is the same dock's middle (see *The middle* in §5), with its own Changes,
Files and Spec in the tools. **A phone has the same tools as tabs** (#129): the dock is narrow
there (`pdNarrow()` is `isPhone()`), one column of tabs in the strip's order, `Chat · Needs you ·
Changes · Files · Board · Spec`, with Panels ▾ in the bar. An open task is that dock's Chat tab
too (`pdTask()` holds on a phone), so its tools are the same tabs, not the task panel's own:
tabs, not a sheet, because they are the same dock and panes as the desktop's strip (no new
component) and the mockup (`a2-…-390.png`) shows a tab row. The conversation's tab names what it holds
(`pdSyncTitles`, Dock's `setTitle`): **on a computer there is no PO tab** (#393, P388): while the conversation's stack is in the page's dock, its title bar is drawn in the top bar (see *The tabs in the bar*, §5) and the bar's `project ▾ / thread ▾` group is the project's tab (its title, "PO" with its project's icon since #386, still names it in its window and a float); its window "PO · *Project*" (`popTitle` names the panel's own project, so a pinned file of another one is "x.md · *Other*"); an Unassigned task in the middle titles it after the task, with no icon. A task of a project with a PO is **a tab of its own** (see *Each project's workspace* below), named after the task. **The header under a tab does not name it again**: the PO's says "PO" (a drawer, which has no tab, keeps "*Project* · PO"), and a docked task panel hides its title (`body.dp-docked … .dp-head h2`). A switch of project or a rename re-titles the tab. Long names are cut by Dock's tab ellipsis (`--dk-tab-max`) with the whole name in its tooltip. On a phone (the narrow dock) a task's conversation tab keeps reading **Chat** (`PD_TITLES`); the PO's is the project's name cut at 112 px (`#po-dock.dk-narrow .dk-tab[data-dk-tab="po-chat"]`), and a long press on a cut tab shows the whole name in a toast. The row scrolls sideways (Board is past a 390 px row's edge). The Tabs rule above ("a tab that renames itself…") is about the task panel's fixed tab set; a dock panel names its content, as a file panel does.

**Each project's workspace** (#386, P374, P376, P377; the drawing `Documents/P374 Workspace plan/drawing.html`).
On a computer the project's tab is first (the bar's `project ▾ / thread ▾` group, #393); **a task of a project with a PO opens as a tab of its own** after the
last tab of the PO's stack (`pdTaskTabEnsure`), the task panel moved into it (`pdPlaceTask`) and lent the
tab's own chat page (`pdFrameLend`: one page per room, kept across clicks). The project's tab in front (a click on the group), or Esc,
closes the task and its tab stays; closing the tab closes the task. Each context (a project, or an Unassigned
task) keeps what it put away (`static/workspace.js`, `cd-pd-ctx`): a project switch puts the other
contexts' chat and file panels away (out of the dock, places kept) and brings this one's back, the tab that
was in front in front, a window as a window (if the click allows, else a tab and one quiet line). **A pin**
(`.pd-pin` on the tab, faint on hover, filled while pinned; the ⋯'s Pin) keeps a chat or file panel in every
project; closing a pinned one unpins it. Nine tabs: the least recently shown unpinned one closes (windows do
not count). **Icons** (`pdTabExtra`, `ldpSwatch`): the PO's tab carries its project's icon; a chat or file
tab carries its panel's project's icon, hidden for this project's own except in a window or a float
(`.pd-ico-cur`), so a pinned tab of another project says whose it is. None on a phone, where a task stays the
Chat tab, and an Unassigned task keeps the middle (the PO's tab titled with it). The drawing's dashed "Put
away" boxes and green outline are annotation, not UI.

A project with a PO opens on its **PO screen**: a Dock (`static/dock`, a vendored copy of the Dock
library; `VERSION` names its commit, v0.24.0 now) of five panels, **PO chat, Needs you, Board, Workspace,
Changes** (`PD_IDS` in `index.html`; Needs you is `points`). The person arranges them: side by side, as tabs of one stack, floating,
on a strip at an edge (slides out on hover or click), minimised, maximised, hidden from the Panels
menu, or popped out into a window of their own. A pinned panel with a strip button minimised
(−, ⋯ › Hide, its open strip button) goes back to that button with no minimised title bar, and
the button reopens it pinned where it was (P292; the library's own from v0.24.0, `pinnedMin`
left at `'strip'`): a stack of strip panels only goes whole, a mixed stack keeps its other tabs
minimised; floating panels and the phone minimise as before. **One click on a minimised panel's title bar
brings it back** (the library's, from v0.3.5: `minClickRestores`, on by default); its controls
keep their own clicks, a drag is not a click, and a double click still maximises (also when the
restored chat's iframe slides under the pointer: for 500 ms after that click the dock's iframes
let clicks through, `pdDblGuard`). The layout is remembered in the browser (`cd-po-dock`; a phone's apart, `cd-phone-tabs`: a new key
since #129, as the older one had Spec hidden), with **Reset layout** at the end of every ⋯ (a phone's Panels ▾ too). The
library is never edited in this repository: a need goes to the Dock project's `ENSEMBLE-NEEDS.md`.
The page has two docks (this one and the task list's, #137): Dock v0.9.0+ keeps one pop-out key
per page, so both docks' windows find their way back (the page's own `pdKeepPopKey` went with
#150; ENSEMBLE-NEEDS item 9 is met).

- **The default** (`pdDefaultLayout`, measured in `tests/test_po_dock.py` and
  `tests/test_tool_strip.py`): on a desktop, at every width, the conversation alone and every tool
  on the strip, none open. A layout saved with a panel that is gone (the Documents panel) loads
  without it: Dock v0.10.0 parks a panel it does not know, so `pdEnsure` tells it to `forget`
  that one. A phone (`MOBILE_MQ`) is one column:
  every panel a tab of one stack, the Chat first and Spec last; nothing floats, sits on a strip or
  pops out there, and a tab is not dragged.
- **Icon:** the top bar's mark is the wordmark, or where it does not fit the app's icon
  (`/static/icons/favicon.svg`, 22px; see *The wordmark* in §5.1), and a popped-out panel's window
  takes the icon as its own (`pdPopIcon`).
- **Tokens:** the library's `--dk-*` tokens read Ensemble's own (`--dk-bg` `--bg`, `--dk-bg2`
  `--surface-sunken`, `--dk-bg3` `--surface`, `--dk-line` `--border`, `--dk-accent` `--accent`,
  `--dk-focus` `--focus-ring`, …) in `:root`, so every theme and the person's accent apply without a
  theme block; its `css/theme.css` is not loaded. Its size tokens put its chrome's type and shapes on
  Ensemble's scale (`--dk-font-chrome`, `--dk-fs-tab`, `--dk-tab-case`, `--dk-badge-*`, `--dk-radius`,
  `--dk-float-shadow`, …); its stylesheet is loaded first and Ensemble's rules after it do the rest
  (button sizes, hover and selected grounds, the focus ring).
- **Chrome:** a title bar is 32px on `--surface-sunken` with a `--border` under it. A tab is
  `--fs-200` at 600 in `--fg-subtle`, `--fg` on hover (`--dk-tab-fg`, `--dk-tab-hover-fg`: Dock's own
  hover rule, since v0.19, beats a page's plain `.dk-tab:hover`), sentence case; the one in front is
  `--selected-fg` on `--selected-bg` with a 4px `--accent` line under it (§1's selected tab).
  **A right-click on a tab** is Dock's tab menu (v0.21, on by default): the tab's ⋯ items, a file's
  "Open in new window" among them, without bringing the tab to the front. Ensemble's own right-clicks
  (a file in Files, a task card, the chat's frame) prevent the event, and Dock leaves those alone. The bar's controls (**⋯** and **−**, the library's
  default, not `headButtons: 'classic'`) are Subtle buttons, 24px, `--hover`; ⋯'s menu and its
  submenus are the library's `.dk-menu`s, styled as every menu below. A splitter is 5px of `--bg`,
  `--border-strong` on hover, `--accent` while dragged or focused (a control you are using). An edge
  strip is `--surface-sunken`; the tool strip's buttons are square icon buttons (Default: `--surface`,
  `--border`, the icon in its `--tool-*` colour, 55% of the strip), their count 10px 600 `--fg` on `--surface`
  in the icon's corner; the one open is `--selected-bg` with `--selected-fg`, its icon too. A text strip button
  (a panel without an icon) is its name, `--fs-200`, 500. A floating window and a slid-out strip panel are `--r-300` with
  `--e-200`; docked panels have a border, no shadow (§2). The drop preview is the drop target of §1.
  Menus are `--surface-overlay`, `--r-300`, `--e-200`, rows 32px.
- **Panels ▾ is in the top bar on a phone** (`#bar-here`, §5.1; a Default button, `pdCtlHtml`;
  not on a desktop in layout A): each panel
  with its check, then Reset layout. Nothing sits between the bar and the dock. No tab row: the panels are the
  tabs. A tab asked for from elsewhere (a diff's Open file, an old "workspace" tab) brings its panel
  forward instead.
- **Panel code never looks its elements up by id in the main document** (`PD.els`, or `pdById`,
  which is the library's `byId`), and asks an element for its own document and window
  (`el.ownerDocument`: focus, a selection, a menu's room): a popped-out panel's elements are in its
  window's document. A popped-out window gets the page's stylesheets, its theme attributes, its
  document-wide listeners (`DOC_LISTENERS`, the library's own left out) and its frames' messages,
  so a click, a key or a selection there works as here. **What opens over the page opens where the
  person is working** (`pdHostDoc`, the library's `hostDoc`): the page's dialog (`pdModal()`, never
  `$('#modal')` to open one), a toast, a menu under its button, a selection's Comment button; `$`
  finds an element in a popped-out window when this page has none.
- **The PO's header** (`poHeadHtml`, #126, the mockup's conversation header): its avatar,
  "PO" at `--fs-400` 600 (a drawer says "*Project* · PO"),
  and one `--fs-200` `--fg-muted` line of what is true: agent and model, the project (a drawer only), its open tasks (`poOpenCount`), the run chip, what needs you. **Resume** is
  the one button (Default), and only while the PO is not running; Switch agent and the PO's task
  wait in a `⋯` menu (`.po-menu`, `--surface-overlay`, `--e-200`; `poMenuItems` is the data), whose
  items keep their `data-po`. Esc or a click elsewhere closes it; the header is not rewritten while
  it is open. A drawer keeps its `×`. Pop out is the panel's own (⋯ › View Mode › Window, #148);
  this `⋯` is interim (`data-interim="dock-menu"`): its items can go into the panel's ⋯ the way
  the task's did in #150 (`pdMenuItems`, Dock's `menuItems` hook); a small follow-up.
- **The PO chat** is in its panel: `#po-panel` moves into the PO chat panel on a PO screen and back
  home (the drawer) anywhere else (`pdPlaceChat`, with `moveBefore`, so its iframe keeps its page;
  the library moves panels the same way, so a layout change reloads no chat and no open file).
  While the panel is hidden or popped out it waits at home, hidden with `visibility`, never
  `display`. Popped out, the panel's window holds a chat of its own (removed in `onPopIn`, before the
  panel comes back); the one here stays loaded.
- **A popped-out window has no "Back to main window"** (the CEO's P50): `popBackButton: false`
  leaves the button out entirely; no Ensemble CSS needed. Closing hides the panel in Window mode.
  The window's ⋯ → View Mode docks it back; Panels or its retained active strip button reopens a
  hidden window. A reload of this page keeps the window and takes it back (#204; Dock's adoption since #205).
- **The roadmap** is the fifth tool while the PO is in front (#389): that slot reads **Roadmap**
  (route-to-a-flag glyph, `--tool-spec`) for the PO and **Spec** for an open task — one panel, one
  saved place (`spec`), its title set by `pdRoadmapSync` (`PD.dock.setTitle`). The Roadmap panel is
  `#rm-panel` in its tool form (`.rm-tool`, `.rm-t`), built like the Spec: a quiet line (ROADMAP.md
  · saved … · Edit), the roadmap in the Spec's block (`.dp-spec`), the text above its preview while
  editing; it follows ROADMAP.md while open (`rmLoad`, every 4 s at most). Documents' first row
  (Roadmap), Go to file and old roadmap links open the tool (`pdOpenRoadmap`); in panels mode the
  roadmap is never a Files tab. A PO has no Spec tool.
- **Phone:** the same dock, narrow (the library's `narrow`, switched by `setNarrow` on resize; its
  layout kept apart, under `cd-phone-tabs`): one column of tabs, no control that moves a panel.
  The tab row is `--touch-min` tall (plus its 1px rule) and scrolls sideways; the dock fills the
  height under the chrome (`--vv-h`). An open task's tabs sit straight under the bar (no gap, no
  border: `body.dp-docked main`), and its own `×` is gone (the bar's `←` closes it).
- **Phone keyboard (#453):** iOS keeps the page's height and scrolls the visual viewport down to
  the field. While a phone types, the page is pinned to the visible part (`html.vv-kbd body`, at
  `--vv-top`, `--vv-h` tall; index.html and a /session page of its own): so the box sits right
  above the keyboard. Nothing may size a chat from `--vv-h` without also following `--vv-top`, and
  a phone keyboard test scrolls the visual viewport (`offsetTop`), not only shortens it.
- **Keys** (the library's): F6 / Shift+F6 go between the stacks, the arrow keys along a stack's tabs;
  Tab reaches a stack's front tab only.

### Message editor

The chat's box (`#compose` in `session.html`; `edSerialize` and `pointItems` are the reference) is a
small editor: the words at the top are the message, as ever, and under them **numbered points**, each
a block with its own text, its own images and its own balloon links. It replaced the `To` drop-down:
a message is directed with its `@codex` / `@claude` prefix, which the placeholder names.

- **A point is a block:** its number (`--fg-muted`, `--fs-200`, 600) beside a box that grows with its
  words, its image chips (`.att-chips`, as the head's) and its balloon links as `ref-chip`s under the
  box, and Move up · Move down · Remove as Subtle buttons (24px, `--fg-subtle`, words in `aria-label`).
  The block is `--surface` with a `--border` that turns `--border-strong` while a box in it has focus.
  Nothing in the editor is a colour of its own.
- **Keys:** Ctrl/⌘+Enter sends; Ctrl/⌘+Shift+Enter adds a point; Enter in a point is a new line in
  it; Tab in the last point adds one once it has words (otherwise Tab moves focus, as a keyboard user
  expects); Backspace in an empty point removes it; `1. ` or `- ` typed at the very start of the head
  turns its words into the first point. The placeholders say so, so they are `--fg-muted`, never
  the browser's default grey. The head's is short (`composePlaceholder`): who it goes to, how to
  direct it and the keys, "Message the PO — @codex or @claude to direct it · #18 links a task ·
  Ctrl+Enter sends" (no `@` part in a one-agent chat); numbered asks and images have buttons.
- **With a mouse the box is one card** (layout A, #126; compacted in #169):
  `--surface`, a `--border-strong` edge (`--focus-ring` while you type), `--r-300`, 24px from the
  column's sides in the original layout; the compact layout uses 12px sides and 8px at its foot. The input, shared
  **+** menu and **Send** occupy one row, and nothing else does: the words get the box's width
  (at least 70% of it at 1728, #232). The input grows with its text from a one-row minimum
  to an 88px cap; Send stays at the box's foot as it grows. Its height and Send's hit target must stay fixed between pointerdown and click;
  focus or blur must never shrink the box under a pressed Send.
  With a mouse its height can be set by hand (#274): a bar on its top edge shows at rest as a short
  centred grip, 32px by 3px in `--border-strong` (`--border` in High contrast, where the strong one
  is 13:1), so it reads as there but quiet (1.9-2.6:1 on `--surface`, 4.5:1 in High contrast; P229).
  Hovered or held it is an `--accent` line across the box, focused the `--focus-ring`. A phone has no bar.
  A menu opening upward from the workspace's box (its frame is as tall as the box) gets room above
  it: the frame grows up over the chats, clear there, and keeps its place, so they do not move (P227).
  The menu contains Attach, Paste an image (where the clipboard can be read: an iPhone offers no Paste
  in a text box for a picture-only clipboard, #454), Add an ask and Team activity. Send remains visible. A thread's
  "Also send to chat" is a quiet line under the input, never in its row. The hint says only what
  happens to a send (sending, an error, a blocked reason); an empty hint takes no room. Latest lives beside Send, never over a
  balloon. The placeholder only names the recipient; routing and shortcuts remain in its title.
  Every send-like control (Send, answers, Submit comments, the feedback preview) posts through
  `sendJson` (static/hub-resilience.js) and is never busy past its deadline (20 s; feedback send
  45 s): it ends sent, "Not sent: …" with the text kept, or "Not confirmed: … Send again, it is
  posted only once" (#251).
- **The state is said once, never in the box** (#232): one dot and a word for the conversation,
  working / waiting for you / idle / stopped — reply resumes / resuming…, its seats in the
  tooltip ("claude (engineer): working · claude-2 (reviewer): idle"). The PO's is first on the
  PO header's sub-line, a task's is `.dp-run` in its header, a pop-out's is beside its title
  (`#status`). Every such header marks it `data-state-room="<room>"`; an embedded chat shows its
  own one-line `#state-line` only while no marked header of its room is on screen and uncovered
  (a docked chat panel, a phone's thread tab). An open ask likewise: the chat's `#ask-line` hides only
  while the header on screen says the same ask (`placeAsk()`, ED-507).
- **The PO is called PO**: every seat of a PO's room (`claude`, `claude-2`, `codex` after a
  switch) reads "PO" in balloons, the live tail, Stop and the terminal head; its kind and model
  go in a tooltip. A task's seats keep their names.
- **Sent as one message the hub reads:** `## Points (N)`, the head, then one `**N.**` item per point
  with its `[image] <name>` lines inside it (an empty point is dropped; no point at all sends the
  words alone). The hub gives each item its own `P` number, chip and reminder (`points.py`), puts each
  image's stored path in its item (`message_refs.with_images`) and writes an item's `[ref …]` blocks
  inside that item. The person's balloon shows it as a numbered list, each item with its thumbnails,
  its link chips and its own point chip and control (`pointItemsHtml`); a folded row says "3 points ·
  its first words".
- **The draft** (words, points, images) is kept per room in `sessionStorage` and comes back after a
  reload; Send clears it. The editor never grows past half of the visible height (`--vv-h` on a
  phone): it scrolls within itself.
- **Phone:** every control and chip is `--touch-min`, every box `--fs-400`; the header and info bar
  step aside while any box in the editor has focus, as they did for the one box.

### Balloons

With a mouse (layout A, #126, from the mockup; the same media gate as the box's card), a chat reads
as a conversation: **your balloon is a bubble on the right** (`align-self: flex-end`, at most 85% of
the column, `--hover`, no edge), and **an agent's is plain text** on the page's ground, no box,
under its header. This reverses the old left-aligned balloons with an edge: who said what reads at
a glance. **A chat fills its panel** (#236): no column, no line-length cap in a balloon; the panel
the person sizes is the measure (a cap that keeps prose readable on a wide screen would leave a
third of the panel empty).

- **An Ensemble address never shows (P358).** A bare link to this hub (loopback, this page's
  host, a tailnet name or address), or one alone in a code span, draws as the thing's name: a
  card as a `ref-chip` with its question clipped to 60 characters, a message as its chip, a
  file view as the file's name, a task's chat as its task chip (`#N`). The stored text is not
  changed; another website's address stays as written. Where a message is plain text (an Inbox
  row, a notification) the hub writes the name in its place (`hub_links.names`).
- **A balloon is authored by whoever supplied its input, not by the transcript role.** Agent
  transcripts call every input `user`, including lines and first prompts typed by the hub. The
  hub's persisted input provenance is authoritative: draw those as **Hub** in the hub's sunken,
  folded row style, or as the represented sender it records (**PO**, `#18 codex`, another
  project's PO). They are team activity, never the person's bubble, a point/Your ask, or part of
  the person-only view, and they do not create unread news by themselves. Prefix recognition is
  only the compatibility fallback for transcripts from before provenance was recorded. Only an
  input the person actually submitted (the message box, their comment or their quick-answer
  click) uses their name and right-hand balloon.

- **The header** (`.from`) is `--fs-200` 400 `--fg-muted`, sentence case, the name `--fg-subtle`
  500; an agent's starts with its 20px avatar (`::before`, "C" or "X" on `--agent-*-bg/-fg`).
- **Role labels** (`.rl`, #361) identify the sender in balloons, the PO chat header, and thread reply
  rows. The PO label takes its project's colour from the project-list square (`ldpColour`): the same
  `--c-*-bold` fill, with AA-contrast white or dark text; use that token's `-fg` shade if neither
  text colour passes 4.5:1. A project whose uploaded icon has a hue has that colour as its own
  (P366, `ProjectColour.pick` returns it; the hub's `icon_colour.shades` moves its lightness per
  theme so the text keeps 4.5:1). An unknown other project's PO keeps the violet label. Engineer, reviewer, person and outside labels keep
  their existing colours.
- The hub's rows keep their sunken rows; a send on its way keeps its dashed edge.
- **Phone:** the same, full width under the bar's two rows (#129).

### The chat's filter (#304)

A threaded chat has one row of pills over its balloons (`#chat-filters`, session.html):
**All · Threads N · Unread N**. Topics were removed (P345): there is no Topics pill, popover or
filter, and nothing reads `~/.ensemble/topics/`.
One is pressed at a time (`aria-pressed`, `--selected-bg`/`--selected-fg`); the counts are
`.cf-n`, the pill's own colour at 75%, and none shows until the hub sent it.
- **All** the channel; **Threads** only the balloons of a thread with replies (the hub's
  `&threads=1`; an unanswered balloon is no thread); **Unread** the threads with new replies,
  newest first.
- A filter on says so in `#filter-note` ("Showing threads only", "Showing threads with new
  replies") with **Show all**.
- The choice is kept per chat in this browser (`ens-chat-filter:<room>`); a stored filter that is
  neither Threads nor Unread (a topic kept from before P345) is All, and its key is dropped. A
  link to a balloon the filter hides puts the filter back to All, then lands.
- 28px pills, 44px (`--touch-min`) on a coarse pointer; the row never scrolls the page sideways at
  360px. A thread page has no filter row.
- There is **no Topics panel** in the PO page's dock: a layout saved with one opens without it
  (Dock parks the unknown panel). An old topic link (`&topic=`, `#topic-…`) opens the PO chat;
  the hub's `/api/room/topics` answers 410.

### A send on its way

What the person sent that the conversation does not show yet (`sendHtml` in `session.html`; the
hub's `sends.py` keeps it). It is their balloon with a **dashed** edge and one line under it saying
where it is, in words: "Queued: it goes in once the session is up.", "Delivered, not yet read by the
agent." (with **Hide**), or "Not delivered: *reason*." with **Retry** and **Discard**. Once the
hub has found it in a one-agent chat's transcript (in any session of the seat: one before a rotation, a switch or
a handover counts), it says "Read by the agent." with a solid edge until its turn is drawn (#245).

- **Never on a timer or a row count.** It goes only when the turn that holds it is drawn (it is then
  replaced by that balloon in the same draw, never gone and back), or on Discard or Hide. Every copy
  of the chat and a reload show it, because the hub holds it.
- Queued and delivered are fine, so their line is `--fg-muted`; not delivered is wrong, so its line
  is `--c-danger-fg` with the danger edge. **No opacity:** a faded balloon took its text below 4.5:1.
- Retry · Discard · Hide are the compact buttons of `.pend-state`, `--touch-min` on a phone.

### Run chip

`● working` · `● idle` · `◯ running a command since 15:45` · `not started` · `not running`.

`running a command` (ED-212) is a task whose turn ended waiting on a command of its own (the row's
`runState: "command"`, since `runSince`): the `--run-idle` ring, because nothing is thinking, but
its own words, because it is not idle — it carries on by itself when the command ends. The list
row's dot and the switcher's dot say the same in their tooltip.

**`not running` must read as calm, never as an error** — grey text, grey dot, no red, no border, no
icon, same weight as every other card. It is the state the whole board sits in for a minute after
every hub restart. If it ever looks broken, the design has failed.

### A choice from a list, in Settings

A setting whose values the hub knows is a `<select class="pref-select">` under its `<label
class="pref-label" for>`, never free text (Settings' *Agent models*, #145, is the reference:
`renderAgentModels` in `index.html`). 32px, `--surface` on `--border-strong`, `--r-200`, the value in
`--font-mono` at `--fs-200`; `--touch-min` tall with `--fs-400` text on a phone.

- **The first option is "leave it to the other side", and says what that is now:** "Codex's own
  default (currently gpt-6-astra)". The rest are what can be chosen, fetched, never typed into the page.
- **What is in effect is also said in words under the select** (`.cfg-hint`, `role="status"`): a
  phone's select cuts a long choice short, and a consequence (the pool a model draws on) has no room
  in an option.
- **A choice is saved as it is made;** there is no Save button (Settings › Appearance alone has
  one: it previews, see *Every look choice is on one page*). The select keeps the focus and
  its place meanwhile (never disabled, never rewritten while someone is in it), so arrow keys step
  through it; choices are saved in the order they were made. A refused choice shows the hub's
  reason in the toast and the select goes back to what is saved. A value saved earlier that is no
  longer offered stays in the list, marked, until another is chosen.
- Not red, not amber: a choice is not a state.

### The task list (left)

Layout A's list (#115, built in #123 from #114's switcher): every project's tasks and POs in one
300px column (`--sw-w`) left of every desktop page, under the bar, from the top of the page to the
bottom. It is how the person gets around; the board stays the planning view. `index.html`'s
`swGroups` / `swListHtml` (the "Task switcher" block) are the reference, and `#switcher` is one
self-contained component, so a later layout can host it elsewhere.

- **No Tasks panel on a computer; Inbox and Projects on its left strip** (#322, P285 amended by
  P287 and P289): the list dock's panels beside the page are `inbox` (`#ld-inbox`) and `projects`
  (`#ld-projects`), on its 52px left strip (`LD_STRIP`, icon over name) as the PO dock's right strip
  shows the tools, on every desktop screen. **One open at a time**: by default both are **pinned as
  two tabs of one stack** (260px, `LD_IBX_W`) left of the page, the Inbox in front; a strip button
  brings its own panel to the front (Dock focuses a pinned panel; a click on the one in front
  minimises it). Both keep their strip buttons; the Inbox's carries its count
  (`LD.dock.setBadge('inbox')`). Dock's `defaultLayout` keeps no strip place for a pinned panel, so
  `ldDefaults()` pins both from the strip after a fresh start and after Reset layout. The stack's
  head shows only its active title (Inbox or Projects) with ⋯ and −: the left strip switches
  panels, and Dock has no headless stack.
  **The open Inbox gives back the strip's width** (#358, its drawing's option A): while the Inbox is
  pinned and shown and the left strip holds only its button, `ldInboxMark()` sets
  `body.ld-ibx-open` and the strip is `display: none`, so the panel starts at x 0. Its count is
  then the heading's `INBOX · <where> · N`; − puts it away and the strip comes back with the icon
  and the red count, whose click opens it again. Floating, in its window, unpinned (slid out) or
  put away, the strip shows: its button is the way back. A reload keeps either state through
  Dock's layout. Do not add a second count or a control in the Inbox's head for this.
  The Projects panel: a PROJECTS heading (`.ldp-title`, as `.ph`), then `nav#ld-projs.ldp`
  (`ldpModel` / `ldpHtml` / `ldpPaint`): **All**, then every project: the pinned in the person's own order (#362), then the
  unpinned by Inbox count, highest first, then by name A to Z (by id for equal names), so opening
  or working in one never moves it; the one you are in keeps its place while its own count falls
  (#376) (`LDP_N` = 9, then
  "N more projects"), each with an 8px swatch (`.ldp-sw`; projects have no colour of their own, so
  `ldpColour(pid)` picks a status token's bold shade by a hash of the id: never treat it as a
  status) and its count of what waits on you as a pill in the "Waiting for you" pair
  (`.ldp-n`: `--c-warning-bg`, `--c-warning-fg` at 600, on every row, the selected one too; none at
  zero), the same amber as the project switcher's count (`.pm-needs`; #388, GitHub issue 54);
  after a separator the **loose rows**: tasks and sessions in no
  project (the old list's folded Unassigned group, `LDP_LOOSE_N` = 5, then "N more tasks · M
  sessions in no project"), each with a small muted "task" / "session" label (a task: its state's dot, and under its name what it
  does now, `.ldp-now`, ED-507) and a ⋯ (also its
  right click) with Open and Make PO (`SessionActions.makePoItem`; a `.dcm` menu on `body`). A
  project row scopes the Inbox to it and opens its PO screen, or its page (the Board) without a PO;
  a tool slid out on the right (the Board) slides back out for the new project. A loose row opens
  its conversation and scopes the Inbox to it (`'room:<id>'`). The Inbox panel is the Inbox only:
  its head small uppercase muted "INBOX · <where> · N" (`.ibx-title-listed`, no This project / All
  switch), its rows flat cards (`ul.ibx-cards`, `data-stage`). Its head's **Clear all** acts on
  dismissible rows in the visible scope, with the old confirm and Undo; a dismissible row also
  has **Done with this**. A check row retains **Done**, and answer cards retain **Close**.
  **Older questions are listed, not counted** (#360, P333 option A): the head's N, the project
  pills, the strip badge and the bar count only what waits; the older questions (`d.older`, ones
  the person wrote past in their chat) come last under their own heading, `li.ibx-older-head`:
  "OLDER QUESTIONS · N" (`.ibx-older-t`, as the head) and "You wrote past them in their chat"
  (`.ibx-older-why`, `IBX_OLDER_WHY`), a `--border` hairline above it unless it comes first. Their
  cards are quiet: a `--border-strong` bar, `--surface-sunken`, a 500 `--fg-subtle` title. A row
  with nothing waiting but older questions shows their number as an outlined grey pill
  (`.ldp-n.ldp-old`: transparent, inset 1px `--border-strong`, `--fg-muted`; selected rows too),
  never a filled one, so a 0 above listed cards is always explained. The grouped Inbox (phone pane,
  PO dock tab) puts the same why line under its "Older questions N" head.
  **Threads under a project** (#420, GitHub issue 68, its drawing's option A): a project with a PO
  chat that has threads (the hub's `threads: {n, sig}` on the project, `threads.summary`) gets a
  caret (`.ldp-car`, absolute in the 12px gutter, `aria-expanded`, not a Tab stop) and unfolds into
  `.ldp-thr` (`role="group"`, a 1px `--border` line on its left) under its row: **Main chat**, the 5
  latest threads by `updatedAt` (what the chat's Threads filter lists), then **All N threads…**
  (`.ldp-tall`, muted, underlined), which opens that filter. Rows are 24px `.ldp-trow`: the unread
  dot (`.ldp-tdot`, `--c-discovery-bold`), the name cut with an ellipsis, the amber pill for a
  thread that needs you, the age as thread ▾ shows it (`.ldp-age`, `--fs-100` `--fg-muted`). The
  thread on screen is `--selected-fg` 600 with an inset 2px `--accent` bar. A click selects a project
  and leaves its fold alone; a double-click or a double tap on the row folds or unfolds it (its
  second click selects nothing again, and rows are `touch-action: manipulation`, so a double tap
  never zooms); the caret folds it without changing the selection; the fold state is per browser
  (`cd-ldp-open`). **Rows are stable**: `LDT`'s groups are kept out of `LDP.sig` and patched in place
  (dot, pill, age, current), and a new, gone or reordered row waits while the pointer or the
  keyboard is in the list (as `LDP_HOLD_MS`). A click shows the thread in place in the PO chat
  (as thread ▾'s pick, selecting its project first); Ctrl/⌘-click or the middle button opens it
  as a tab. Keyboard: ↑/↓ move through projects and threads, → unfolds and then enters, ← folds or
  goes up to the project, Enter opens, Ctrl/⌘+Enter as a tab. Hovering the rows does not light
  the project's ⋯, pin or grip. On a phone the project switcher (`#proj-menu`) puts the current
  project's Main chat and 3 latest under its row (`.pm-thr`, `--touch-min` rows, no caret). The top
  bar's thread ▾ stays.
  **Deleting a thread** (#461, GitHub issue 81): each thread row (never Main chat or All N threads…)
  is a `.ldp-tline` holding the row and a 24×20 ⋯ (`.ldp-tmenu`, not a Tab stop) that takes the age's
  place while the pointer is on the row, the row has the keyboard focus or its menu is open. The ⋯,
  a right click, Shift+F10 or the menu key open the `.dcm` menu Open · Open as a tab (its `kbd`
  Ctrl/⌘-click) · rule · **Delete thread…** (danger, last); the Delete key on the row asks at once.
  It asks with the page's confirm (Cancel focused, **Delete thread** danger), naming what goes and
  what is kept, with an amber `.cf-warn` line (its lead in bold) for an open question in the thread
  or a running task reporting in it. It is the hub's one thread delete (`POST /api/room/threads`):
  the row goes, the focus goes to the next row, the chat goes back to Main if the thread was on
  screen, its tab closes, and a toast says it. The phone's `.pm-thr` rows have no ⋯.
  **Renaming a thread** (#472, GitHub issue 88): the same menu holds **Rename thread…** (its `kbd`
  F2, an ordinary item) after the rule, just above Delete thread…; F2 on a focused thread row does
  it too (computer only; never Main chat, All N threads… or Team activity). The row becomes
  `.ldp-tedit` (24px, the row button and ⋯ hidden by `.ldp-renaming`) holding `input.ldp-tname`
  (20px, `--surface`, `--border-strong`, the 1px `--focus-ring`), its text selected and the automatic
  title as placeholder (empty = back to it). Enter or a click elsewhere saves, Esc cancels, both give
  the focus back to the row; it is the chat pencil's rename (`POST /api/room/thread/name`), and a
  failure puts the old name back with a toast.
  Which scope: a loose task open in the middle, else the PO screen's project, else the one the
  bar names (`ibxLdPid()`). While the
  Inbox is on screen or on its strip the bar's **Inbox N** gives way (`body.ld-ibx`); in its own
  window it comes back. The Inbox hides only from its window (`can`). The PO dock has **no Inbox
  on a computer** (`pdEnsure` builds it without one); a phone is unchanged: no list dock, the list
  is a pane and the PO dock keeps its Inbox tab (#311). Panels ▾ has no Tasks row (only under the
  test hook `window.ensListDocked`, which keeps #137's docked list for the older list tests). The
  old Tasks-list text filter and Recent / Grouped by status / Grouped by project views retire with
  that desktop panel. The bar's Find a task searches across tasks; Projects' All and project rows
  select scope; the Board has List / Board, its own filter, workflow columns and Done (including
  older tasks). The bar's switcher (#303) also keeps project settings and New project. A layout
  stored before #322 (`ldMigrate`, flag
  `cd-list-dock-a5`) moves once: a saved `list` panel is parked by the dock, the Inbox goes onto
  the strip at place 0, pinned, on its strip or floating as the PO dock kept it (`pdIbxWasNote()`
  reads `cd-tool-strip`). A layout stored before Projects (flag `cd-list-dock-a6`,
  `ldMigrateProjects`) gets Projects on the left strip after the Inbox, pinned into the Inbox's
  stack where the Inbox is pinned. On a PO screen the page's minimum is what the PO dock needs
  (`ldPageMin()`: its middle, its strip, and room for a tool beside it while the panel at 240px
  still fits), so the left panel gives way first, not the conversation. A resize to a phone's
  width adds the Inbox to the PO dock after its narrow layout loads; back on a computer it is
  taken out and forgotten there.
  A phone (≤ 640px) has a conversation as its home and the list as one of its panes (#307, below).
  Do not add a route that only the list offers.

- **A Dock panel of its own** (#137, "The list as a dock panel"): on a desktop `#switcher` is the
  `list` panel of a second dock, `#list-dock`, laid over the area under the bar (fixed, `z-index` 15,
  clicks going through it); its other panel is `#ld-page`, an empty stand-in for the page (the
  `fill`, no title bar, never moved). **Shown, it goes docked at the left and pinned** (its home): 300px on
  `--surface-sunken` (the mockup's ground: the list is where you go, the middle what you read), the
  splitter (5px) on its right, no shadow. Its ⋯ and − are the tools' (Dock v0.5.1): View Mode
  (Dock Pinned, Dock Unpinned: a 44px left strip with its icon, sliding out beside the middle,
  Undock: over it, Float, Window), Move To (the four sides), Maximise, and − (minimise). Docked and
  slid out, ⋯ and − sit at the right end of its own head row (no tab: the filter keeps its width;
  Move To replaces the drag), so pinned it looks as before; floating, minimised or maximised it has
  Dock's full title bar. At the top or the bottom it is a 240px band, and each axis keeps its own
  size, a resized one too (Dock v0.10.0's `layout.depth`, kept in the layout: the page's
  `ldAxisSize` and its `cd-list-dock-axis` key went with #150, `ldMake` clears the old key once;
  ENSEMBLE-NEEDS item 10); slid out there it spans the width. Slid out, it
  leaves the middle 360px across or 200px down, and Dock lays out the flyout's room to the panel's
  own size (item 12; `ldInsets` only sets the page's insets now). Closing its window or the window's Hide hides it in Window mode;
  Panels reopens it even when it has no former strip button. A reload keeps its window (#204, #205), with
  no notice. **The page
  follows the stand-in** (`ldInsets` → `--list-w`, `--list-r`, `--list-t`, `--list-b` on `body`):
  it takes the room the list leaves, unpinned, floating or in its window. Slid out, the list goes
  back on a click elsewhere, in a conversation's frame (Dock v0.14.1, or `pdChatClicked`) or once a row is opened. In
  its own window a row still opens the conversation in the main window (the list's code stays in
  the page). The layout is kept per browser (`cd-list-dock`). Before the library loads, or where it
  cannot, `#switcher` is the fixed column (`body.sw-on` gives `main` `padding-left: var(--list-w) + 20px`).
- **On a phone it is a pane** (#307, `phList()`, `PH_PANE`): home is a conversation (the last
  one, `cd-last-conv`, else the PO of the project opened last, else any PO: `phOpenHome`); over it
  one pane at a time, the **Inbox** (`#ph-inbox`, the bar's Inbox), the **task list** (the project
  menu's *Task list*, `data-ph-list`) or the **project switcher** (the project menu itself, full
  screen, `body.ph-switch`). Opening one closes the others; a conversation opening closes them all
  (`phPanesClose`). The list pane covers the screen under the bar (`body.ph-list`). A row opens its
  conversation full screen; the bar's `←` (`barBack`, `phBackTo`) closes a pane to the conversation,
  takes a task back to the pane it was opened from (`PH_FROM`; the list where it was, its scroll and
  the row last opened marked: `PH_BACK`), else to its project's PO; Esc on a phone is `←`. A task
  that closes by itself (archived, deleted: `closeTask()`) goes back the same way. The Inbox pane in
  project scope with nothing there but rows elsewhere says so and offers "N in other projects"
  (`.ibx-others`). Every row, group head
  that folds, "Show all" and head control is `--touch-min`. Its foot is a quiet **Project cards**
  (`#sw-cards`, phone only): the project cards, with their Unassigned card, as a page of their own
  (`PH_CARDS`; also the project menu's All projects, which only a phone has), whose `←` goes back
  to the list. It stays (#135): on a phone it is the one way to a project without a PO and to
  **+ New project**, since the project menu sits in the bar's second row, hidden on the list.
- **It is the app's home and its alarm** (#135): the bell, its tray, the Needs you page, the
  desktop's home cards and the PO pill are gone. A desktop opens on the list plus the last
  conversation (`cd-last-conv`), else the first Needs you entry, else an empty middle ("Pick a task
  or a PO in the list", with **+ New project**; a search typed there shows the flat table). Every
  way that led to Needs you (the wordmark on a desktop, `#needs`, a page saved on the old Needs you
  page) lands on the list with Needs you scrolled into view and its head focused (`swShowNeeds`);
  on a phone the list comes back where it was, then scrolls there. A project chosen in the list's
  filter that would hide a Needs you entry gives way to All projects then: the bell showed every
  project's.
- **Its head** is one quiet control, a native `select` with its box and arrow drawn away
  (`.sw-pick`): the project filter as a chip on `--selected-bg` (`#sw-proj`: "All projects", then
  every registered project by name; it narrows what you see), remembered per browser
  (`cd-switcher-project`). The list's view is in its panel's ⋯ (`swMenuItems`, #189): **Recent
  activity** (the default), **Grouped by status**, **Grouped by project**, the one shown ticked;
  a grouped view is remembered per browser (`cd-switcher-view`; #123's `cd-switcher-group` is not
  read, so everyone starts on the recent list).
- **The recent list** (#189, GitHub issue 12; `swRecent`), shown while every project is and the
  filter is empty: one group, **Recent activity**, latest activity first, of each project's **PO**
  and the **tasks in no project**, then Unassigned folded at the foot. A project's task is never a
  row of it (its PO, the Board and search reach it). Activity is what each row already carries
  (`swActivity`: the newest of `updatedAt`, `newsAt` and its ask's time; nothing read per row); a
  PO's is its own and its tasks'. **What a project's tasks say is on its PO's row**: its dot takes
  the tone of a task that needs you (the worst first), else follows the PO's own terminal (its
  tasks' running count is in the line under it); and a line under
  the row (`swSigHtml`, `.sw-tasks`, indented to the title, `--fs-200` `--fg-muted`, after any
  Details) says "1 needs you #12 · 2 ready for your check #3 #5 · 3 running · 1 done today",
  "needs you" in `--fg` 600, each number a small `.sw-tk` (mono, `--surface` on `--border`,
  `--r-100`; the title cut short when it has no number; the first three, then "+N";
  `--touch-min` on a phone) that opens its task. A project with no PO has a row (`data-proj`,
  opening the project) only while one of its tasks says something. Unassigned keeps the sessions in
  no project that are no task (your own conversations, Make PO). One project chosen, or any filter
  text, shows the groups below; a filter then also lists **Other tasks** (every task in no group:
  idle, parked, done before today), so it finds any task, each row naming its project.
- **The grouped view's six groups, in this order:** **Needs you** (`/api/attention`'s items less finished reports,
  oldest first: blocked or waiting POs, a PO that could not start with its message waiting, held
  PO-to-PO wakes and every task that waits on you), **Running** (live tasks not waiting for
  a check, by project and number, so a row does not jump each time its agent takes a turn),
  **Ready for your check** (In review, reported finished, or paused part way; not Done; oldest
  first), **Projects** (each project's PO, latest news first), **Unassigned** (#128: every session
  in no project, the person's own terminal sessions and tasks started without one, newest first;
  the newest 10, and the open one after them, then a quiet "Show all (N)" line, `.sw-more`; only
  sessions the page holds a row for, so every row opens; no drafts or archived ones, as in every
  group; left out while one project is chosen) and **Done today** (Done and last changed since
  midnight). Unassigned and Done today are folded in a `details`. The name is the one the home
  card, the project menu and the Move to project picker already use for the same sessions. Group
  heads are sentence case, `--fs-200` 600 in `--fg-subtle`, the count after the name in
  `--fg-muted`. **An empty group is its head alone**, quieter (500, `--fg-muted`) with its `0`: the
  list keeps its shape, so no group comes and goes under the pointer as tasks move.
- **Full names on hover** (#170, extended to Changes by #172): a task-list `.sw-row` whose
  `.sw-title`, or a Changes file/folder `.chf` whose `.nm`, is measured as truncated expands after
  320 ms of mouse hover; moving to the next row switches at once. Keyboard focus
  expands at once. The expanded copy is aligned over the row and keeps all of that row's content:
  the task row's dot, number, age and reason, or the Changes row's caret/status, name/path and `+N −M` count. It
  is solid (`--hover` laid over `--surface`, `--selected-bg` for the open row; never a translucent
  token alone, or the conversation's text shows through) with `--e-200`, and grows toward the middle (leftward when docked on the right).
  For a right-docked list use the Dock side, including after resizing it wider than half the window.
  It wraps the name at the current window's edge and never widens the page. The copy lives in that
  window's `body` at z-index 50: above the list Dock's z-index 15, Dock strips and docked panels,
  below menus, the selection Comment/Copy bar at 60 and dialogs. Hide it while a menu is opened.
  If a wrapped copy covers the next row or its Details control, pointer travel within the original
  list column must reach that underlying control; clicking it must act on the underlying row.
  The same shared helper and raised-row treatment serve both lists; the Workspace Files tree is
  deliberately not included. The checkbox beside the task list's filter, labelled **Full names** with the full accessible name
  **Show full names on hover**, is on by default and saves
  `cd-switcher-full-names` per browser. On `(hover: none)` there is no expansion.
  #337 wires the same helper and setting (also in Settings › Appearance) to the left panel's
  project, task and session rows and the Inbox title, and to cut panel tabs (Dock `.dk-tab`, workspace
  `.wst-tab`): a raised tab keeps its strip's height and type, grows leftwards near the window's
  right edge, and passes clicks, ×, right click and drag to the tab under it; while the setting is on,
  an expanding tab drops its native `title` tooltip.
- **Group: project** (`swByProject`): a head per project (its open task count), its PO first
  (once, with its lozenge if it needs you), then its tasks in the status groups' order; then
  Unassigned, which holds the tasks in no project, and Done today, both folded.
- **A row is two lines.** One: the state's 8px dot, the key (`--font-mono` `--fs-200`
  `--fg-muted`) and title (`--fs-300`, one line, ellipsis, the full text in the tooltip) and the
  age at the end (`--fs-100`, `--fg-muted`, ticks in place). The dot (`swState`) says the state in
  the colour that means it: what needs you in its lozenge's tone, an agent working now
  `--run-working` (green, "working"; a PO row is green while the PO or one of its tasks works,
  "working: N of its tasks"), a terminal that runs and does nothing a `--run-idle` ring ("idle:
  running, not working"), news you have not read `--c-discovery-bold` ("new", standing in for the
  unread dot, and the title goes 600), else `--run-off` ("stopped", "done, stopped"); it carries its words in
  `aria-label`. Two (`--fs-200`, `--fg-muted`, indented to the title): Needs you's lozenge, then
  one line of words, the project first: who is on a running task ("claude, codex"), or why a task
  is ready ("in review", "reported", "paused"), then `+ −`. An Unassigned row gives the folder it
  ran in, and `past session` (it opens read only) or `task, not running` when it is not running.
  A PO row is "*Project* · PO", then "N answers to check · M asks open" (or what it is doing:
  idle, working, not running). **A Needs you row** (`.sw-row.needs`) says since when it waits
  ("since 14:05", else its age), names the agent in line two, and adds a third line (`.sw-why`,
  `--fs-200` `--fg-muted`, two lines at most) with the reason; the tooltip holds the reason and a
  dead agent's last screen. A tooltip is never the only copy (§8.3), so where there is more than
  the row shows (a last screen, or a reason its two lines cut off, measured where it is drawn and
  again when the list resizes: letters, not a character count, decide) a quiet **Details** line under
  the row (`.sw-diag-btn`, a disclosure with `▸`/`▾`, `--touch-min` on a phone) opens the reason in
  full and the last screen in `--font-mono` (`.sw-diag`, on `--surface`), kept open across redraws.
  A row you can settle yourself (an ask or report its agent put, a room waiting on you, a marked
  ask; never a wall, a prompt, a death, a message not delivered or held) always has Details, and in
  it a compact **Done with this** (`.rm-btn.sw-done`, 24px): it records `dealtAt` on the room
  (`POST /api/attention/done`) and the row leaves; an ask made later brings it back (#193).
  Waiting for you follows one rule for a PO row and a task row: an ask you have read and that is
  old leaves the list. A PO's row names its agent too.
- **Selected** is `--selected-bg`: the open task, else the PO on screen (its project's page, or
  its drawer). Its muted words step up to `--fg-subtle` there and under the pointer (`--fg-muted`
  and `.tno` on `--selected-bg` or `--hover` are under 4.5:1 in Light).
- **A row opens what it names where it opens today:** a task in its panel over the page you are
  on; a PO on its project's screen (the PO chat revealed).
- **It never moves under the pointer:** while hovered, rows keep their group and place
  (`swFreeze`); what changed lands when the pointer leaves. It redraws with the board's refresh and
  `/api/attention`'s, no poller of its own.

---

## 5. Layout and navigation rules

**Three fixed zones and one overlay.** Top bar (global, thin) · the task list on the left (*where
you can go*, §4) · content (*what you are looking at*) · the issue view as an overlay. Nothing else moves.

1. **Nothing about the current view goes in the top bar.** The bar carries identity, where-am-I,
   search, what-needs-me, me, create. Filters, counts, grouping and sort belong to the view that owns
   them. This rule is what keeps the bar thin after the next five features — it is the reason the bar
   got heavy the first time.

   **One bar, one order, at every width** (#107). Left to right: **where you are** (the
   wordmark, which is the way home, `/`, then the project's name as a Subtle button with a caret:
   the project switcher (#303, see *The project switcher* below), which also holds the project's
   settings, its kind and key and, for a documents project without one, setting up its PO; on a
   computer with a PO's dock it is followed by **thread ▾** and the conversation's tabs, see
   *The tabs in the bar* below; elsewhere on a desktop by the breadcrumb, see
   *The bar's breadcrumb* below), then **what you can do here** (`#bar-here`:
   a phone's PO screen's **Panels ▾**, `pdCtlHtml`; empty elsewhere), then the global group:
   **Inbox N** (`#inbox-btn`, #302: how many things wait on you in every project; on a computer it
   gives way while the list dock's left strip has the Inbox (#322) and comes back while the Inbox is
   in its own window, where it reveals it; on a phone, in row one, it opens the Inbox pane, #307), search,
   the plan chip, the avatar and **Create ▾** (a menu, see *Create's menu* in §4). Panels is the one control about the page below that the
   bar carries: a PO screen has no other row to hold it, and the bar is where the page's own
   controls start. Nothing else joins `#bar-here` without replacing something.

   **The wordmark** (#108; `#bar-home`, drawn by `tools/make_wordmark.py`, which writes the SVG
   between its markers in `index.html`) is ENSEMBLE in the icon's bars: the icon is its E, the
   other letters are bars and stems on the icon's grid in `--fg`. It is the link home (on a desktop,
   the list's Needs you; on a phone, home: the conversation, `phOpenHome`), named
   "Ensemble, all projects" (`aria-label`; the SVG is `aria-hidden`, the icon's `alt` empty).
   - **Sizes:** the icon 22px and the letters 15.84px (the E inside the icon), 125 × 22px in all (124.5 in the SVG),
     in a 32px link (44px on a phone). Never scaled to fit: where the word does not fit, the icon
     alone (`img.logo`, 22px) takes its place. The word shows above 900px and on a phone from
     410px (row one, on home and in a project, with the back arrow and the name on row two); the
     icon alone from 641px to 900px (a long project name and the plan chip leave the word no room
     at 768) and on a phone under 410px (row one's controls take 262px).
   - **Colour:** tokens only, so it reads in every theme: `--fg` for the letters, and the icon's
     own colours inside its tile. The other two variants (`lanes`: each E the icon's coral, mint
     and amber bars; `gradient`: the word in the icon's blue to violet) read `--wm-lane-1…3`
     and `--wm-from`/`--wm-to`, set in each theme block and measured at 4.88:1 or better on its
     `--surface`. Switching is `py tools/make_wordmark.py lanes`; `--preview DIR` draws all three in
     every theme with the contrast table.
   - Nothing else joins it: no product name in text, no badge but a non-default instance's.

   **The tabs in the bar** (#393, P388, P391; the drawing `Documents/P388 Tabs in the top bar/plan.html`;
   `barTabsSync`, `body.bar-tabs`, tested in `tests/test_bar_tabs_cdp.py`): on a computer while a
   conversation with the dock is in the middle (a PO screen, or a task in no project), the bar is
   **one row**: `ENSEMBLE / project ▾ / thread ▾`, a thin divider (`.bar-vr`), then the
   conversation's tabs, then search and the rest. There is no second row of tabs.
   - **The group is the project's tab** (`#bar-grp`): `project ▾ / thread ▾` together stand for the
     conversation's own tab, which is not drawn in the row. While the conversation is in front the
     group is underlined as a selected tab (`.bar-grp.on`, an inset 2px `--accent` line); a click
     on it (not on a ▾) brings the conversation to the front with the Send box on it (its thread in
     place, if one is shown: `wcFront('po-chat', true)`).
   - **The project's crumb is a breadcrumb's** (#396, P403; the drawing `Documents/P403 Back to
     Main/drawing.html`; `projSwitchName`, `thrMain`, tested in `tests/test_bar_main_cdp.py`): its
     name (icon + name, `.pj-nm`) and its ▾ are **two hit areas** of one button, each lit on its own
     on hover (the button itself has no hover). The **name**: a thread shown in place → back to the
     main conversation (tooltip "Back to the main conversation"; the same as thread ▾ → Main
     conversation); another tab in front → the conversation to the front ("Show the
     conversation"); on Main with the conversation in front → project ▾, as before (the
     switcher's own tooltip). The **▾** is always project ▾. **One focus stop**: Enter does what
     the name does, ArrowDown opens the menu (`aria-description` says so when they differ). The
     task crumb of a task in no project is split the same way. A phone, and the breadcrumb of a
     project without a PO, keep the whole button as the menu.
   - **The tabs** are Dock's own title bar of the conversation's stack, fixed over `#bar-tabs`
     (`.bt-head`, placed by `--bt-l/-w/-t/-h`), so a tab drags, closes, has its pin and menu as
     anywhere in the dock; the ⋯ follows the last tab. Inactive tabs are `--fg-subtle`, the one in
     front `--fg`, all at `--fs-200`. **Many tabs:** names shrink first (each to 72px at least);
     then the row scrolls and Dock's ▾ says how many are out of view, **"+N ▾"** (`barTabsMore`).
     While that stack is out of the page's dock (a window, a float, minimised) the bar shows the group alone.
   - **thread ▾** (`#thr-switch`, `#thr-menu`, `thrMenuHtml`) names the thread shown in place, or
     **Main**. Its menu: a head "*Project* threads, latest first", **Main conversation**, the threads
     latest first with their age ("today", "2 d"), the shown one marked; a task's room has none yet
     ("No threads yet."); under a rule the tip "Ctrl/⌘-click: open as a new tab". A pick shows the
     thread in place; Ctrl/⌘ (or a middle click) opens it as a tab of its own after the last tab (see
     *A thread of the PO chat shows in place or as a tab* in §4).
   - **No trail on a computer**: `› task › tool › file` is gone (`crumbState` returns the project
     alone): a task, a tool and a file are named on their tabs. A phone keeps its trail (below).
   - **A task in no project** is the top level: `ENSEMBLE / # task ▾ / thread ▾` (`barTopTask`), the
     task's ▾ the project switcher. The switcher lists, after All projects, **Tasks in no project**
     (`projFreeHtml`: a computer only, eight at most, latest first, each with the list's task icon in
     a 22px box, `.pm-tico`); a pick makes that task the top level. They step aside while the filter
     holds text.

   **The bar's breadcrumb** (layout A, #124; a desktop, `body.mid`, where the tabs are not in the
   bar, that is a project without a PO; a phone's below; `crumbsOf`, `barCrumbs` and
   `crumbGo` in `index.html`, tested in `tests/test_middle.py`): one line after the wordmark,
   `ENSEMBLE / project ▾ › #18 the task › its tool › the file`, four levels at most.
   - **Every part is at the body size** (`--fs-300`, #126, as the mockup): weight says where you
     are, not size.
   - **The project** is the switcher, `#proj-switch` (name + caret, #303), `--fg` at `--fs-300`
     500. Going up to the project is picking it in the switcher (it is the marked row): its PO's
     conversation (closing an open task), or its board when it has no PO. With no project (home,
     or a task in none) it says All projects.
   - **The project switcher** (`#proj-menu`, `projMenuHtml`; tested in
     `tests/test_project_switcher.py`): **Recent** (three at most, newest first: the projects this
     browser opened, `cd-proj-opened`, and the list's recent POs and pages, `projRecent`), a rule,
     **All projects N** with a filter (name or key, `projMatches`; it has the keyboard on a desktop,
     not on a phone, 16px there) over every project by name, Unassigned last, then this project's
     settings and **New project…**. Each row carries the project's unread dot and its Inbox count.
     While the filter holds text, Recent and the settings step aside; Enter opens the first match,
     Escape clears the filter, then closes. A phone's list starts with All projects as cards.
   - **Then** the conversation: the open task's number and title; the
     tool (a task's tab other than Activity, or a project
     without a PO's Workspace or Changes tab); the file open in that Workspace or Changes, by its
     name, the whole path in its tooltip.
   - **Every part but the last is a Subtle button that goes up one level**, in `--fg-subtle`:
     the conversation closes the tool and keeps the conversation (a task's Activity); the tool goes back to its list (Changes: the diff closes; Workspace: the tree, the
     file shown in it). The last part is where you are: plain `--fg`, 500, `aria-current`.
   - **A file that is a panel of the dock** (#150, `crumbWsPanel`): while its panel is on screen
     (in front of its stack, or in a window of its own) it is where you are, `› Files › README.md`,
     whether or not the tree is out; its Files part brings the tree (the flyout, a phone's Files
     tab) with the file shown in it, and the file part stays, since the panel is still there.
   - Separators are `›` in `--fg-muted`, not read aloud. Each part ellipsises, the task's title
     first (`flex-shrink: 4`), so the bar keeps one row; search gives up width before it does.
   - Written only when it changes (`writeSlot`). **A phone** shows it only while a task is open,
     in the bar's second row (#129): `← project ▾ › #18 title › tab › file`, every part
     `--touch-min` tall; the tab is the dock's tab in front of the Chat (`crumbState`), and the
     task's part brings the Chat back. The project's part goes to its screen; `←` goes to the list.

   **The global group on a desktop** (layout A, #126): where you are fills the left, so only the
   gap before search grows. **Search** is a quiet box of about 300px on `--surface-sunken`
   (`--surface` while you type), "Search or jump to…", with its key as a `kbd` (`/`, the page's
   shortcut; the mockup's ⌘K does not exist) that goes while you type. It is never focused on load:
   that made `/` useless. The bar has no PO pill and no bell (#135): each PO is a row of the list,
   and what needs you is the list's Needs you.

   **A project page has no rows of its own above its content.** No status row: what needs you is the
   list's Needs you; what changed is on the Changes panel tab (a badge) or the Changes tab (a
   `.ptab-n` count), and on a phone's cards page in its top row. No crumbs
   row: the project's name is in the bar. A project without a PO keeps one row, its tabs
   (`.ptabs`) with the board/list switch at their end. `--chrome-h` is the bar plus that row;
   re-measure it if a row is ever added (a Workspace or Changes tab must fit the screen, no page
   scroll).

   **A PO is a row of the list, not a control in the bar** (#135: the pill is gone). Its row in
   Projects names it and carries the person's own points with it ("N answers to check · M asks
   open", see *Points* in §4) and its lozenge only when it needs you. It opens on its project's
   screen, the PO chat revealed; on a desktop an open task in the middle gives way to it (the
   middle holds one conversation), and a phone does the same (#129, `poMidGo()`). The drawer
   (`openPoOf`, `PO_PEEK`) is left only for a page whose dock failed to load.

   **A live session is built once and never reloaded by navigation.** The PO's conversation is one
   iframe in `#po-panel`. On the PO screen it sits inside the PO chat panel; everywhere else it is a
   fixed drawer. It moves between the two only through `pdPlaceChat`/`pdMove`, which use
   `moveBefore` so the iframe keeps its page (a plain `appendChild` would reload it; browsers
   without `moveBefore` do reload it then). Never rebuild it, and never move it any other way.
   **The middle** (layout A, #124; a desktop, `body.mid`, set by `midSync` from `MOBILE_MQ`).
   The screen is list (left, the task switcher, `--list-w`) | middle | the tool strip (#125, see
   *Panels* in §4). The middle holds **one conversation**, full height under the bar: a project's PO
   or a task's. Both are the dock's middle: an open task's `#detail-panel` moves into the
   conversation's place (`pdPlaceTask`, with `moveBefore`, so its live chat keeps its page;
   `body.dp-docked`), its tabs go, and its Changes, Workspace, Spec and Details panes move into the
   tools (`dpPlacePanes`; a tool holding a task's pane shows it instead of the PO's, `.pd-for-task`).
   Opening a task on a desktop makes its project the page's (so Needs you and the Board are its
   project's; closing it lands there), also for a project without a PO, whose open task gets the
   strip too. **The conversation fills it** (#236): the PO chat's header, Open questions, Needs you,
   balloons and message box, and a task's header, tabs and chat, are as wide as the panel; only a
   task's Spec and Details prose keeps to `--conv-w` (880px). Opening a task replaces what the middle showed; closing it (×, Esc, the project's
   crumb, the PO's row) gives it back. The page does not scroll; each pane scrolls inside itself.
   Where the dock cannot load, the task panel has its tabs as in step 2 (`Activity · Changes ·
   Workspace · Spec · Details`, see *Tabs*).
   **A phone** (#129, #307) has no list beside it: one screen at a time. A conversation is home and
   the Inbox, the list and the switcher are panes over it (§4 *The task list*); a row opens the
   conversation full screen, in the same dock (narrow: its tools are tabs, see *Panels*), and the
   project becomes the page's there too. `←` in the bar closes it and goes back to the pane it came from.
2. **The board groups; it never sorts.** Priority first, then most recently updated, in *both* views.
   The hover-freeze works by being the **only** place ordering happens — any second sort defeats it and
   cards move under the cursor. Two tasks must never swap places because someone flipped the view
   switch.
3. **Nothing moves under the cursor.** Order *and* grouping are frozen while the mouse is over the
   view. Applies to agent-driven column changes too.

   **The freeze holds placement, not content.** A card's column and its position in that column are
   frozen; its run dot, attention lozenge and elapsed time keep updating. The cheapest way to stop
   things moving is to stop re-rendering, and that is wrong — *what is running now* is one of the four
   questions this design answers, so a board that goes stale under the cursor fails as badly as one
   whose cards move under it. A dot changing colour in place moves nothing.

   **The same holds inside a panel built once.** The task panel is a shell (a header slot and panes)
   built once per task, so its live session, its file viewer and an unsent comment survive a refresh.
   Give each slot its **own** signature: the header is rewritten whenever status, attention, workflow,
   priority or the summary change; a pane is rebuilt only when what it shows changes. One signature
   for both either freezes the header on a stale "● working" or rebuilds the panes and loses their
   state. Key the shell on the task alone, and never rewrite a slot while a menu inside it is open.

   **Nothing a person can click is replaced on a timer.** Text that changes on its own, such as an
   elapsed time like "updated 11s ago", is kept out of every render signature and patched in place;
   a view is rebuilt only when what it shows changes. A click whose press and release straddle a
   replacement lands on two different elements and the browser never fires it, so a rebuild on every
   refresh makes controls silently dead on exactly the busy tasks people watch. It also drops keyboard
   focus to `<body>`. When a genuine change does rebuild a header, put focus back on the equivalent
   control. The board's cards are the reference: `.cwhen` updates in place and the card stays the
   same element.

   **Strip the text, keep the timestamp.** The signature drops only the ticking *text* and keeps the
   timestamp it is computed from: `<span data-ago="1788975798">` keeps its attribute. Then the clock
   passing changes nothing, while a real new timestamp, such as an agent posting, still counts as a
   change and resets the age. Stripping the whole span would freeze every age at its first value,
   trading dead clicks for stale content. `withoutAgo()` in `index.html` is the reference.

4. **A filter may persist only while its state is visible in the filter row.** Filters survive a
   reload, which is safe *because* the chips show what is active — the menu hides the controls, never
   the state. If the chips are ever removed, persistence must go with them, or the user returns to a
   list silently hiding rows with nothing on screen saying why.
5. **Never show an absence without its reason.** Whenever the UI shows less than everything, the cause
   is on screen next to the gap — a dismissable chip for each active filter, `+ N older` under an aged
   Done column, and an empty tab that says what would fill it (*"No branch yet — nothing has run."*).
   A gap with no visible cause is read as a bug, and it is the single most common navigation failure:
   a task looks like it vanished when in fact something is hiding it. This rule generalises three
   separate cases; treat any new one the same way.

6. **One badge per question.** `Needs you` has a count, `Active` has a count, a project has a count. No
   other number in the chrome.
7. **Colour is never the only signal.** Every lozenge is a word; every dot has a chip beside it. The
   design must survive being printed in grey.
8. **A card never drops a signal to fit.** Board columns never wrap and never shrink below 248px;
   horizontal scroll is the escape valve. Page gutter 24px, 16px below 900px.

   On a project's PO screen the board is the Board panel (see *Panels* in §4), however wide the
   person makes it; its pane scrolls both ways. On a desktop, whenever columns lie past the edge of
   the pane, it shows a fade and a `›` naming them. A phone swipes its board and gets neither. (The
   *Board wide* and *Board beside the PO* layouts of 2026-09-11 gave way to the panels.)
9. **No destination pages: the list is where you go** (#135). `Needs you` and `Active` were once
   pages that had to replace whatever view was showing, from every starting view; a control that
   looked as if it responded and did nothing was the bug they kept having. Needs you is now the
   list's first group, always on screen on a desktop, and every way that led to it lands there
   (`swShowNeeds`). A new place to go is a group or a row of the list, not a page with its own
   route; if an old address has to keep working, send it to the list.

### Attention vs. columns — a boundary that will decay if you let it

`Needs you` means **something is stuck or waiting on a reply right now** — it clears itself when the
condition ends. It is not a to-do list. A project's PO is no task, and appears there (named `PO`,
opening its conversation) only when it is `blocked`, `waiting_for_you` or `agent_gone`, never idle
or `stalled`.

*In review* is a **column**, not an attention state: it is queued work for the owner, which is what a
column is for. Do not feed columns into the notification count, or the count stops meaning "unblock
something" and starts meaning "everything outstanding", at which point nobody reads it.

Notifications have **no read/unread state**. An entry exists if and only if the condition holds. The
only exception is `agent_gone`, which nothing else can clear, so it gets an explicit Dismiss.

---

## 6. Board and workflow

Columns are **Backlog · To do · In progress · In review · Done**, from the persisted `workflow` field.

Run state is shown on the card and is **never** a column. This is not a style preference: run state is
computed from an in-memory PTY registry, so columns built on it empty into the last column on every hub
restart, and cards move between columns as agents finish asynchronously.

Transitions are a mix of automatic and human — see `design.md` §3.2 for the current matrix. Two rules
regardless of who moves a card:

- **An agent may declare its own transition** (it knows its own intent) but **must never infer one from
  silence.** "Finished quietly" and "stuck" are indistinguishable from outside a live PTY; the codebase
  already documents this surrender in `attention.py`.
- **The owner's drag always wins**, and is always available for every column.

The hub moves a card by itself in one case: **merged work goes to Done.** When a task's branch has
commits of its own and all of them are on `main`, the PO's progress check (`digest.py`) moves the card
to Done. This is the PO's merge acting — a fact in git — not an inference from silence. It moves a card
once per merge, and not at all if the card was moved after the merge (`workflowAt` against the time
`main` first held the work), so a card the owner drags back out of Done stays out. A branch with no
commits yet is never read as merged, although it too has nothing ahead of `main`.

Agent-driven transitions are also described in the **`ensemble` skill**, which every agent reads. If
you change transition behaviour, change both, or they drift.

---

## 7. Before you commit

- [ ] No raw hex in any rule — tokens only
- [ ] `--accent` used only where §1 allows
- [ ] Nothing new is red unless it is wrong or destructive
- [ ] Any new colour pair measured, ≥ 4.5:1 in **every** theme
- [ ] No new `box-shadow`, radius, font weight or spacing value outside the scale
- [ ] No `opacity` on text, and nothing below `--fs-100`
- [ ] A state that is fine carries no colour; an uncertain one is amber and marked by a glyph
- [ ] A panel's header updates on a status change without rebuilding its panes
- [ ] Nothing clickable is replaced on a timer: ticking text is patched in place, and a refresh
      keeps the same elements
- [ ] Every way to Needs you (the wordmark on a desktop, `#needs`) lands on the list's Needs you
- [ ] No hard-coded header/chrome offset
- [ ] At most two lozenges on a card or row
- [ ] Nothing added to the top bar that belongs to a view
- [ ] Checked at a narrow laptop width **and** wide, in Light first and then every other theme
- [ ] The list still does not reorder while the mouse is over it
- [ ] Checked at 360 and 430px in an iframe and at a landscape phone size: §8 holds; at 1280,
      1440 and 1728 the conversation shares and geometry meet §9

---

## 8. Phone

The dashboard, the chat and the file view are used from a phone. A phone is a touch screen of 360–430px
in portrait, about 390px tall in landscape, with an on-screen keyboard that takes half the height. The
audit that wrote this section is `phone-audit.md` in the task folder for *Make Ensemble work properly on
a phone*.

**Which query.** `index.html` switches to its phone layout at
`(max-width: 640px), (max-width: 1024px) and (pointer: coarse)` — `MOBILE_MQ` in the script, the same
text in the stylesheet. `session.html` and `fileview.html` use **`(pointer: coarse)` alone**: on a
desktop they sit in the task panel, the PO's drawer and the Workspace pane, all narrower than 640px, and
a width query would restyle them there. Phone rules go inside those blocks and nowhere else, so the
desktop is untouched by construction.

**Nothing wider than the screen.** iOS zooms a page out to fit content wider than the screen, whatever
the viewport tag asks, and the page then looks like a desktop one (#295). Wide content wraps or scrolls in
a box of its own; all three pages carry `shrink-to-fit=no` and clip their root on a touch screen. When a
phone still draws the page wider than its screen (Safari's Request Desktop Website, its page zoom),
`#wide-banner` says so with the two widths. `tests/test_phone_width_cdp.py` holds this.

1. **Every tap target is at least `--touch-min` (44px)** in both directions. When the look must stay
   small (a 16px lozenge that is also a picker), give it an invisible `::after` margin instead of a
   bigger box — and remember a sideways-scrolling row clips that margin, so the row carries it as
   padding.
2. **Every field is `--fs-400` (16px) on a phone.** A phone zooms the page into any focused field
   smaller than that and leaves it zoomed.
3. **Nothing needs hover.** Whatever a pointer reveals on hover is simply shown. A `title` tooltip may
   add detail, never carry the only copy of something.
4. **The bar fits 360px: six 44px targets and Create.** Identity shrinks to the icon under 410px
   (the wordmark from 410px, §5.1); search folds into a button and
   opens over the bar, and stays open while it holds a query (§5.5: a filtered list shows why); the
   plan chip moves into the avatar menu, and its warnings still reach the banner. Anything new for the
   bar on a phone must replace something, not squeeze it.

   **A phone's bar is always two rows** (#129, #307: home is a conversation now, so the project
   and its menu are always there) (`body.row2`):
   row one is the wordmark, then search, the avatar and Create; row two is the
   back arrow `←` (`#bar-back`, `phBackTo`: a pane to the conversation, a task to the pane it came
   from or its PO; hidden on a PO's conversation; phone only, the wordmark is the way back elsewhere),
   the project's name with its menu, truncated, where you are in it (an open task's breadcrumb) and
   Panels at the end. `--header-h` is redeclared on `body.row2` so everything hanging off the bar
   follows. Phone chat uses two 44px rows without the old inter-row padding (#167).
5. **An open task never covers the bar.** The bar is the way to the PO and to the project. On a phone
   the task takes the whole width *under* the bar's two rows and the dock's tabs, and the PO's row
   in the list goes to the PO's screen (the task closes, as on a desktop).
6. **The keyboard never covers a composer.** The viewport tag carries
   `interactive-widget=resizes-content` (Android then shrinks the page); for iOS, which shrinks only
   the visual viewport, the pages set `--vv-h`/`--vv-top` from `visualViewport` and size anything
   pinned to the bottom from them. Never pin a composer with `100vh`.
7. **A popover or comment box opens at the top, not the middle.** Centred, it sits under the keyboard
   it opens.
8. **Touch selection is followed through `selectionchange`**, not `touchend`: the handles adjust the
   selection after the finger lifts.
9. **Two panes side by side become one above the other** below the phone breakpoint, or one at a
   time (Changes: the files, then the diff with **‹ Files** back, §4 *Changes*). Beside each other on
   390px, the file got 79px.

   **The Workspace shows one pane at a time** (`wsPaintPane`, class `ws-tree` on `.wsp`): the file,
   whole height, when a tab is shown; the tree and Find when there is no file, or when asked for
   (**Files**, first in the path bar; Show in the tree; a folder in the path). From the tree, the
   file's name with `›` (at the end of the Find row) goes back to it. Both panes share one grid
   cell; the one not showing is `visibility: hidden`, never `display: none`, so the file's viewer
   keeps its page and size. Neither switch shows off a phone.
10. **Measure it.** Use CDP touch emulation and verify `(pointer: coarse)` matches. If the host
    cannot emulate it, rewrite the query in a test copy of the page (the audit's proxy does it for
    `?_coarse=1`). Give emulated frames phone scrollbars: a desktop frame's 9px scrollbar makes
    every layout 9px narrower than on the phone it stands for.
11. **The conversation gets the screen** (#167). At 390×844 with the keyboard closed, the
    message scroller should occupy at least 60% of the whole viewport. Measure the scroller,
    excluding header, notices and composer, in task and PO chat at 360, 390 and 430px.
    Use CDP touch emulation; check `matchMedia` before substituting a coarse query.
    Phone navigation rules require width below 768px; the report disclosure, composer controls,
    focus marks and normal-flow notices are shared with desktop (§9), including narrow frames.
12. **One metadata row; one notice.** The breadcrumb owns the title. The task's metadata row
    carries workflow, attention, priority and run state; actions including End are in the
    existing tab strip's menu. The PO's header is one row too. Under it the now line (ED-507, §4
    "What a task does now and next") is one disclosure of two short lines, Now and Next, with
    What happened inside it. An open ask turns that same line into the notice, whose link jumps
    to the complete message; What happened is also in the task menu. Never wrap the notice
    into paragraphs above the conversation. Selected tabs use selected background/text and
    a 4px accent underline; the message awaiting an answer has a warning-colour leading edge
    and a Reply needed label in the warning foreground/background pair. Clear that mark when the ask closes.
    Use short phone labels (PO reply, Your reply, stopped) so every metadata state fits at
    360px, including a working or stopped agent and every priority. Keep an expanded report
    open and at the same reading position through status/report refreshes in the same room;
    switching rooms starts a new disclosure.
13. **A compact composer, always reachable.** One input row with Send, a 44px `+` menu for
    Attach / Paste an image / Add an ask / Team activity, and a 44px Latest arrow when needed. Team activity's
    menu item states whether it is folded or shown. The agents' state is not in the composer:
    the header says it once (#232);
    focus adds a fixed `--focus-ring` inset; text content expands the input. Keep the placeholder short,
    fields at 16px, and every control 44px. Keep navigation visible; never hide it on scroll.
    A pointer press on Send, a quick answer's Send, or Retry starts that action before a Dock
    strip or other host layout can move its frame. Suppress the matching click so it sends once;
    keyboard activation still uses click. A blocked send states its reason beside the button.
    In a quick answer's comment Ctrl/⌘+Enter is its Send (once, as a click is), Enter a new line;
    the Send tooltip names the shortcut. A redraw never takes a card being typed in away: its
    nodes stay (`askKeepFocused`), so focus, caret and selection stay, and its unsent comment is
    kept per room across a reload until sent or emptied.
    The composer menu closes on an outside click or focus change. Escape closes it and
    returns focus to its trigger before other Escape handlers act.
14. **No balloon under chrome.** Notices occupy their own flex rows; balloons cannot shrink
    below their contents. Catch-up is in normal flow, never sticky over messages. Latest is
    in the phone composer, never floating above a balloon. Test at both scroll ends, after
    a notice jump and with the composer focused, including long notices and reports.


## 9. Laptop and desktop conversation focus (#169)

- At 1280 x 800, 1440 x 900 and 1728 x 1117, measure the message scroller against the
  whole viewport in a project task, an Unassigned task and the PO chat. Target at least
  75% at 1728 x 1117 with the composer unfocused and disclosures collapsed. Keep the
  phone's 60% target at 360, 390 and 430 x 844. Verify Light, Dark and Fjord.
- Use the same task header renderers at every width. On desktop the title, workflow,
  attention, priority, run state (with since when) and primary action share one line. Long
  titles truncate with the full title available on hover. Reserve at least 64px for
  the title and never shrink metadata into actions. In narrow dock headers, show the
  run dot and a compact Stop/Resume button with their text alternatives and tooltips;
  shorten waiting labels. Secondary actions stay in the existing dock menu. Never
  give End a row of its own. Check working, stopped/agent-gone and waiting-for-PO
  states with longer ages as well as waiting-for-you.
- The now line (ED-507) is the same disclosure used on phones, here on one line: Now, Next and
  the age. What happened is inside it, after the plan: Markdown in the task's file-link context; absolute path labels become filenames,
  with the full path retained in the link and title. Expanded reports scroll internally
  and retain their open state and reading position through updates.
- Waiting for you keeps its semantic warning emphasis: the now line takes the warning colours,
  and its link jumps to the complete balloon. The Needs you disclosure and Team
  activity control share one row on desktop. Expanded asks stay in flow, never over chat.
- Use the shared one-row composer and fixed focus-ring inset. Keep the selected dock tab's
  selected background/text and 4px accent underline at every width. A message needing an
  answer has a warning edge and Reply needed label; remove it when the ask closes.
- Nothing sticky or floating may cover a balloon. Notices and asks are outside the message
  scroller; catch-up is normal flow; Latest is in the composer. Assert geometry at both
  scroll ends, after jumps, with the input focused and with long reports. No horizontal
  page scroll, including dock frames narrower than the outer viewport.
