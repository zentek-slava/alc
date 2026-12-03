# UI guidelines

The single source for how ALC looks and behaves. Every UI change follows this document; if a change needs something that is not here, extend this document in the same pull request.

The look is **paper and ink**: warm paper, one monospace typeface, ink outlines, hard offset shadows on the things you can act on, pastel fills derived from the Zentek colours. Three pages explain by **stepping through an isometric scene**. The feel is **quiet and obvious**: one primary action per screen, plain language, nothing to learn. Light theme only: there is no dark mode and no toggle. Why the look changed from "liquid glass" is recorded in `docs/adr/0006-interface-design-language.md`.

## Principles

1. **One thing per screen.** Each page answers one question (What came in? What is this draft? What would have been sent? How did the agent handle it?). One primary button at most.
2. **Paper and ink.** Surfaces are flat paper with a border; nothing is translucent, blurred or lit. Text is ink on paper at full legibility.
3. **A hard shadow means "you can press this".** Buttons, chips, the current navigation item and dialogs carry an unblurred ink shadow; resting panels carry only a faint one. Quiet things have a quiet border (`--line`), things you can act on or that are current have an ink border.
4. **Pastels carry category, never meaning on their own.** A colour family says what kind of thing something is (mail amber, agent steps blue, the language model lilac). It is always joined by words, a shape or a dash pattern.
5. **Status is always visible and never colour-only.** Every status has a shape, a word, and a colour.
6. **Use glossary terms exactly.** Labels come from `GLOSSARY.md` (Inbound Mail, Order Draft, Sender, Customer, Outbound Request, Feedback Case). UI copy is English; mail content is shown in its original German.
7. **Server renders, htmx updates, one script draws.** Pages are complete HTML from the server. htmx swaps fragments for live parts (status, lists, forms). Scenes are drawn by `static/js/scene.js` from data the server renders into the page. No client-side state, no build step, no CDN.
8. **The picture never carries the content alone.** A scene is one image with a one-sentence description; everything it shows is also in the step panel, the metric tiles or a list beside it.

## Tokens

All values live in `src/alc/web/static/css/tokens.css`. `components.css` and the scripts read tokens; nothing else writes a raw colour, shadow or duration (the one exception is `static/img/favicon.svg`, an image file that cannot read tokens). The tables below list every token with the value `tokens.css` gives it; `tests/test_ui_guidelines.py` fails when they differ.

#### Colour (Zentek brand)

The brand colours are **sources**: the pastel families are derived from them. They are never used for a large fill.

| Token | Value | Use |
|---|---|---|
| `--zt-green-800` | `#008239` | Zentek green, darkest; source of `--green-deep` |
| `--zt-green-600` | `#3da434` | Zentek green |
| `--zt-green-500` | `#53ab7a` | Zentek green; source of the green family |
| `--zt-green-400` | `#78bf76` | Zentek green, light; source of the green family |
| `--zt-blue-800` | `#004e91` | Zentek blue; `--blue-deep` and the focus ring |
| `--zt-amber-500` | `#eea85c` | Zentek amber; source of the amber family, the amber dot |
| `--zt-ink` | `#272626` | Zentek ink; `--ink` |

#### Paper and ink

| Token | Value | Use |
|---|---|---|
| `--paper` | `#f5eee2` | page background |
| `--paper-raised` | `#fbf7ee` | panels, tiles, tags |
| `--paper-sunk` | `#ede4d3` | wells, hover rows, payloads |
| `--paper-stage` | `#f8f2e7` | the stage floor |
| `--ink` | `#272626` | text, outlines, hard shadows |
| `--ink-2` | `#4c4843` | secondary text (7.9:1 on paper) |
| `--ink-3` | `#6b655c` | muted text (5.0:1 on paper, 4.6:1 on `--paper-sunk`) |
| `--line` | `#cdc2ae` | quiet borders (decorative; never the only sign of a control) |
| `--line-soft` | `#e1d8c7` | hairlines, the isometric grid |
| `--white` | `#fffdf8` | inputs, hovered buttons |
| `--scrim` | `rgba(39, 38, 38, 0.32)` | the veil behind the drawer and the search palette |

#### Pastel families

Seven families, four steps each: `100` wash, `200` fill, `300` strong fill, `deep` for text or marks on the wash. Ink on any `200`/`300` step is at least 7:1; each `deep` on its `100` is at least 6:1 (WCAG AA for text needs 4.5:1). Muted text (`--ink-3`) is never placed on a `200`/`300` fill.

| Token | Value | Use |
|---|---|---|
| `--green-100` | `#e4f1dc` | green: wash |
| `--green-200` | `#cbe5c2` | green: fill |
| `--green-300` | `#add6a5` | green: strong fill |
| `--green-deep` | `#0a6630` | green: text or mark on the wash |
| `--blue-100` | `#e0ebf6` | blue: wash |
| `--blue-200` | `#c5d9ee` | blue: fill |
| `--blue-300` | `#a3c2e3` | blue: strong fill |
| `--blue-deep` | `#004e91` | blue: text or mark on the wash |
| `--amber-100` | `#fbeed8` | amber: wash |
| `--amber-200` | `#f6ddb4` | amber: fill |
| `--amber-300` | `#f0c98c` | amber: strong fill |
| `--amber-deep` | `#7d4405` | amber: text or mark on the wash |
| `--peach-100` | `#fbe5d8` | peach: wash |
| `--peach-200` | `#f5cdb6` | peach: fill |
| `--peach-300` | `#edb292` | peach: strong fill |
| `--peach-deep` | `#8a3c14` | peach: text or mark on the wash |
| `--lilac-100` | `#ebe5f5` | lilac: wash |
| `--lilac-200` | `#d8ceee` | lilac: fill |
| `--lilac-300` | `#c1b2e3` | lilac: strong fill |
| `--lilac-deep` | `#4b3592` | lilac: text or mark on the wash |
| `--red-100` | `#f9e0db` | red: wash |
| `--red-200` | `#f2c5bd` | red: fill |
| `--red-300` | `#e7a398` | red: strong fill |
| `--red-deep` | `#96281d` | red: text or mark on the wash |
| `--sand-100` | `#efe7d7` | sand: wash |
| `--sand-200` | `#e2d6bf` | sand: fill |
| `--sand-300` | `#d0c0a1` | sand: strong fill |
| `--sand-deep` | `#574c3a` | sand: text or mark on the wash |

| Family | Derived from | Used for |
|---|---|---|
| green | Zentek greens `#78bf76` / `#53ab7a` lightened; deep from `#008239` darkened | primary button, current item, the focus ring in scenes, Confirmed, online, ALC's own components |
| blue | Zentek blue `#004e91` lightened; deep is the brand blue itself | agent steps, in-progress Draft States, the database, read and write packets |
| amber | Zentek amber `#eea85c` | Inbound Mail, waiting, Awaiting Confirmation, degraded, developer tools |
| peach | added | Scheduler, KEDA, Stalled, Reklamation |
| lilac | added | the language model, tokens and cost, Order Change/Cancellation |
| red (soft) | added | Handed to Human, hand-over, offline, refused, danger |
| sand | added | neutral, Stubbed, Declined, Not Relevant |

A family is put on an element with a `tone-*` class (`tone-green` … `tone-sand`; `tone-neutral` is sand), which sets `--tone-100`, `--tone-200`, `--tone-300` and `--tone-deep` for the component inside. A chip takes it as `chip--*`.

#### Roles

| Token | Value | Use |
|---|---|---|
| `--accent` | `var(--green-200)` | primary button, current tree item, current step |
| `--accent-strong` | `var(--green-300)` | primary button on hover, the current rail number |
| `--focus` | `var(--zt-blue-800)` | focus ring (7.3:1 on paper) |
| `--status-online` | `#2f9a3f` | Online (circle) |
| `--status-degraded` | `#d98a1f` | Degraded (triangle) |
| `--status-offline` | `#c8412f` | Offline (square) |
| `--status-unknown` | `#8b8478` | Unknown (hollow ring) |
| `--status-stubbed` | `var(--sand-deep)` | Stubbed (dashed ring): presentation only, see "Status vocabulary" |

#### Type

One family: JetBrains Mono (self-hosted, weights 400/500/600/700/800), falling back to the system monospace stack. Ligatures are switched off.

| Token | Value | Use |
|---|---|---|
| `--font` | `"JetBrains Mono", ui-monospace, "SF Mono", SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace` | the one typeface |
| `--text-2xs` | `0.625rem` | 10px: tile captions, keyboard hints |
| `--text-xs` | `0.6875rem` | 11px: caps labels (700, +0.08em), chips |
| `--text-sm` | `0.75rem` | 12px: secondary text, table meta |
| `--text-md` | `0.8125rem` | 13px: body (14px from 1700px width) |
| `--text-lg` | `0.875rem` | 14px: navigation, buttons, card titles, h3 |
| `--text-xl` | `1rem` | 16px: h2 |
| `--text-2xl` | `1.25rem` | 20px: large figures |
| `--text-3xl` | `1.75rem` | 28px: h1 (800) |
| `--leading` | `1.55` | line height of text |
| `--leading-tight` | `1.2` | line height of headings |
| `--tracking-caps` | `0.08em` | letter spacing of caps labels |
| `--measure` | `78ch` | longest comfortable line of running text |

#### Space

| Token | Value | Use |
|---|---|---|
| `--s-1` | `0.25rem` | 4px |
| `--s-2` | `0.5rem` | 8px |
| `--s-3` | `0.75rem` | 12px |
| `--s-4` | `1rem` | 16px |
| `--s-5` | `1.25rem` | 20px |
| `--s-6` | `1.5rem` | 24px |
| `--s-8` | `2rem` | 32px |
| `--s-10` | `2.5rem` | 40px |
| `--s-12` | `3rem` | 48px |

#### Shape

| Token | Value | Use |
|---|---|---|
| `--radius-sm` | `6px` | small marks, kbd, tags, payloads |
| `--radius` | `9px` | buttons, inputs, tiles, cards |
| `--radius-lg` | `14px` | panels, the stage, dialogs |
| `--radius-pill` | `999px` | chips, filter pills |
| `--border` | `1.5px` | every border |
| `--border-quiet` | `var(--border) solid var(--line)` | resting things: panels, inputs at rest, tiles |
| `--border-ink` | `var(--border) solid var(--ink)` | things you can act on, or that are current |

#### The offset shadow system

| Token | Value | Use |
|---|---|---|
| `--shadow-1` | `1.5px 2px 0 0 var(--ink)` | chips, kbd-like marks, the current rail step, a segmented option |
| `--shadow-2` | `2px 3px 0 0 var(--ink)` | buttons, the current tree item |
| `--shadow-3` | `4px 5px 0 0 var(--ink)` | dialogs: the search palette, the sign-in panel, a confirmation, toasts |
| `--shadow-quiet` | `2px 3px 0 0 rgba(39, 38, 38, 0.1)` | resting panels |
| `--shadow-pressed` | `0.5px 1px 0 0 var(--ink)` | while pressed |
| `--shadow-inset` | `inset 1.5px 2px 0 0 rgba(39, 38, 38, 0.08)` | inputs |
| `--press-shift` | `1.5px 2px` | how far a pressed element moves into its shadow |

#### Layout

| Token | Value | Use |
|---|---|---|
| `--topbar-h` | `3.5rem` | top bar height (52px on phones) |
| `--nav-w` | `16.25rem` | navigation tree width (288px from 1700px) |
| `--aside-w` | `20rem` | context panel width (384px from 1700px, 296px up to 1180px) |
| `--gutter` | `var(--s-4)` | gap between panels (20px from 1700px, 12px on phones) |
| `--target-min` | `2rem` | smallest target: 32px |
| `--target-primary` | `2.375rem` | buttons: 38px |
| `--icon-size` | `1.125rem` | icons: 18px |
| `--dot-size` | `0.5rem` | a chip's dot, a tree item's dot |
| `--focus-ring` | `2.5px solid var(--focus)` | the focus outline |
| `--focus-offset` | `2px` | its offset |

#### Motion

| Token | Value | Use |
|---|---|---|
| `--ease-out` | `cubic-bezier(0.22, 0.9, 0.3, 1)` | arrivals |
| `--ease-pop` | `cubic-bezier(0.3, 1.45, 0.5, 1)` | objects landing, with a slight overshoot |
| `--ease-inout` | `cubic-bezier(0.6, 0, 0.3, 1)` | packets, camera, line drawing |
| `--dur-fast` | `150ms` | hover, press |
| `--dur` | `240ms` | rail, palette, drawer |
| `--dur-enter` | `360ms` | step panel items, tags, callouts |
| `--dur-pop` | `450ms` | scene objects landing |
| `--dur-draw` | `520ms` | a line being drawn |
| `--dur-camera` | `620ms` | re-framing the stage |
| `--dur-travel` | `1100ms` | nominal packet crossing (actual time follows line length, 0.7–2.2 s) |
| `--stagger` | `40ms` | between siblings |
| `--toast-life` | `4s` | how long a toast stays |

### Shape, space, type

- **Type.** Body 13px (14px from 1700px width), line height 1.55; headings 1.2: h1 28px/800, h2 16px/700, h3 14px/700. Caps labels are 11px, 700, +0.08em, upper case (table headers, field labels, definition terms, tile captions). Sizes are in rem. Because the face is monospace, a table truncates long German subjects earlier than a proportional face would: tables use fixed layout with an ellipsis and the full value on the detail page.
- **Space.** A 4px scale, `--s-1` (4px) to `--s-12` (48px). The gutter between panels is 16px (20px on wide screens, 12px on phones).
- **Borders.** 1.5px everywhere. Quiet things (resting panels, tiles, cards, pills at rest) use `--line`; things you can act on or that are current (buttons, inputs, chips, the current item, dialogs) use `--ink`.
- **Radii.** 6px (small marks, kbd, tags), 9px (buttons, inputs, tiles, cards), 14px (panels, the stage, dialogs), pill for chips and filter pills.
- **The offset shadow.** A shadow here is a second, unblurred copy of the shape, shifted down-right, in ink. Rules: only one hard-shadow level per nesting depth (a button inside a panel has it, the panel does not); a pressed element moves into its shadow by `--press-shift` and keeps `--shadow-pressed`; a disabled element loses its shadow and its ink border; a busy button stays pressed and shows a small spinner. Scene objects use the same idea: a flat ink-tinted copy of the footprint, shifted 5px/6px.
- **Icons.** `icon(name)` in `components/icon.html`: inline SVG drawn for ALC, a 20 × 20 box, 1.5px round strokes in `currentColor`, shown at 18px; always decorative (`aria-hidden`), so the control it sits in needs its own text. `folder_icon()` is the two-tone folder of the navigation tree (its fills follow the `tone-*` class around it); `brand_mark()` is the ALC mark, an isometric block. No icon font, no icon set, no CDN.

## Layout

Three columns:

1. **Left: the navigation tree** (`--nav-w`). Folders for Inbox, Conversations, Outbox, Knowledge, Feedback, Agent and Architecture, each with a coloured folder icon and, where it has one, a count; their children carry counts per filter or Draft State. See "Navigation tree".
2. **Centre: the content**, or on a step-through page the "lesson": a header, the stage and the step rail. The content column uses the full remaining width; running text stops at `--measure`.
3. **Right: a context panel** (`--aside-w`) where a page has one: the step panel on step-through pages. A page gets it by filling the `aside` block of `base.html` (and names it with `aside_label`); a page that leaves the block empty has no third column. `content_class` adds modifiers to `<main>` (step-through pages: ` content--steps has-stepper`), and `scripts` loads a page's scripts.

**Top bar** (`--topbar-h`, sticky): the menu button (only where the tree is a drawer), the brand, the search button, who is signed in, and "Sign out" (a form with the CSRF token).

**Search palette** (the search button, or Ctrl K / ⌘K): a dialog with one field and a list of pages and recent Conversations (thread token and Draft State). ↑ ↓ move, Enter opens, Esc closes and returns the focus; the dialog keeps the focus while open. Its list comes from `GET /search.json` (signed-in only), fetched on first use. Nothing from a mail is searchable: no subject, no Sender, no text.

**Breakpoints.** From 1700px the tree and the context panel are wider and the body is 14px. Up to 1180px the tree becomes a drawer behind the menu button (Esc or a click outside closes it), rail labels collapse to the current one and the Sender moves under the subject in a `table--stack` table. Up to 860px everything is one column, the context panel comes after the content, and Back/Next of a step-through become a fixed bar at the bottom. Up to 640px `table--stack` tables stack into small cards, the search button shows only its icon and buttons may wrap. Up to 1180px the stage controls keep only their icons. No page scrolls sideways at 390px. Step-through pages fill the window height on desktop, so the stage takes whatever is left.

### Navigation tree

- **Structure.** A folder row has a chevron button that shows or hides its children (`aria-expanded`, `aria-controls`), a link to the folder's page, and a count. The server opens the folder of the page being shown and marks exactly one row with `aria-current="page"`: a child when the page is one, otherwise the folder (an Inbound Mail's page marks Inbox, a Conversation's page marks Conversations, one Conversation's run marks Agent). The current row is a green pill with a hard shadow.
- **What it lists.** Inbox: All, Needs a person, Waiting for Sender, Confirmed (the Inbox views). Conversations: one child per Draft State; each opens the Inbox showing the Inbound Mails of Order Drafts in that state (`/inbox?view=state-…`), the folder itself the mails that belong to any Conversation. Outbox: Outbound Requests, Agent Replies. Knowledge: Knowledge Entries, Knowledge Proposals. Feedback: Feedback Cases, Benchmark. Agent: the Order Draft loop. Architecture: Live (and, with developer tools on, the scene kit demo). A child has a dot in its state's colour or a file icon.
- **Counts.** Numbers of things, not of unread things: Inbound Mails per Inbox view, Conversations per Draft State, Outbound Requests, Agent Replies, active Knowledge Entries, open Knowledge Proposals, open Feedback Cases, Conversations in progress. They come from one small provider (`alc.db.nav.SqlNavCounts`, five aggregate queries) behind a cache of a few seconds (`alc.web.nav.CachedCounts`). A page never waits for them: it renders what the cache holds, and the tree asks `GET /nav/counts` once it has loaded and every 20 s. The answer carries numbers only, one out-of-band `<span>` per count; each count has a fixed minimum width and is right-aligned, so a refresh never moves the tree, closes a folder or takes the keyboard focus. A count that is not known is empty, never a wrong number.
- **Adding a page.** Add it to `_groups()` in `src/alc/web/nav.py` (and to `PAGES` for the palette) and teach `_current()` which paths belong to it. The tree only links to pages the app serves.

## Components

Defined once as Jinja macros in `src/alc/web/templates/components/` and styled in `components.css`. Pages compose these; they do not restyle them. A macro keeps its name and its existing parameters when it is extended: new behaviour comes as an optional parameter.

| Component | Macro | Notes |
|---|---|---|
| Panel | `panel(title=None, actions=None, heading="h2", id=None, extra_class="")` | The paper surface: raised paper, a quiet border, the quiet offset shadow, 14px corners. |
| Page head | `<header class="panel page-head">` | Sits directly on the paper, without a frame: the page title (h1), one sentence saying what the page answers, and its actions (`panel__actions`, with icons) on the right: at most one secondary, plus "Back". `crumbs` above the title where a page has a parent. |
| Button | `button(label, kind="secondary", href=None, type="button", block=False, icon_name=None, small=False)` | Ink border, hard shadow, 9px corners, 38px high (`small=True`: 32px). `primary` is green, `secondary` paper, `danger` soft red, `quiet` has no border or shadow until hovered. Pressing moves it into its shadow. Busy (an htmx request is running, or a plain form was submitted) keeps it pressed and shows a small spinner. Disabled: grey text, quiet border, no shadow. |
| Icon | `icon(name, extra_class="")`, `folder_icon()`, `brand_mark(extra_class="")` | See "Shape, space, type". |
| Status | `status(state, label=None)` | Shape + word (+ optional label). States: `online` (circle), `degraded` (triangle), `offline` (square), `unknown` (hollow ring), and the presentation-only `stubbed` (dashed ring). See "Status vocabulary". Nothing pulses. |
| Chip | `chip(label, tone="neutral", outline=False, tag=False)` | A state is a pill with a dot and the words, an ink border and a small hard shadow: Draft State, delivery state, Stubbed/Real. `tag=True` is a square tag without a dot or shadow, for a Category, so a Category is never mistaken for a Draft State of the same colour. Tones: `green`, `blue`, `amber`, `peach`, `lilac`, `red`, `sand` (`neutral` is sand). `outline=True` (dashed rim, no fill) means nothing is decided yet: an Inbound Mail without a Category shows "Unclassified" this way. |
| Meter | `meter(value)` | A confidence, shown quietly: a thin bar with an ink outline plus the percentage. The bar is decorative, the number carries the value. Below 70 % the bar turns amber. A native `<progress>`, so no inline style. |
| Table | `table(columns, caption=None, body_id=None, extra_class="", sticky=False)` | Caps header with an ink rule under it, hairlines between rows, whole row clickable. See "Tables". |
| Field | `field(label, name, type="text", value="", hint=None, error=None, autocomplete=None, required=False, autofocus=False)` | Caps label above, an input with an ink border on white, hint below, error below in dark red with an icon (and a red wash in the input). Focus shows the focus ring. |
| Textarea field | `textarea_field(label, name, value="", hint=None, error=None, rows=6, maxlength=None, required=False)` | The multi-line field (in `field.html`): same label, hint and error layout as `field`; resizable vertically only. |
| Select field | `select_field(label, name, options, value="", hint=None, error=None)` | A native `<select>` (in `field.html`) with the same layout. `options` is a list of (value, label). |
| Character count | `char_count(for_id, current, maximum)` | Under a textarea with a limit: "n / max characters", rendered by the server and updated while typing (`static/js/app.js`, `aria-live="polite"`); turns dark red and bold above the limit. |
| Choice list | `choices(legend, name, options, value="", error=None, hint=None)` | Radio options in a `<fieldset>` with a legend (`choices.html`): each option is a whole-row target with an optional hint line; the checked one is green with an ink border and a small hard shadow. Error below, like `field`. |
| Filter row | `filter_row(options, current, href, param, label, extra="", counts=None)` | A row of pill links above a list (Inbox views, Outbox targets). `extra` keeps another filter on every link (e.g. `stage=details`), so two rows combine. `counts` maps a value to a number shown after its label. Plain links (`?param=value`), so a filter survives a reload and works without JavaScript; the current one has `aria-current="true"`, the green fill, an ink border and a small hard shadow. A list that is live-refreshed keeps its filter in the `hx-get` URL. |
| Segmented switch | `<div class="segmented">` with `segmented__option` buttons or links | A two-way choice inside a page (a run, or Walkthrough/Live); the chosen option has `aria-pressed="true"` (a button) or `aria-current="true"` (a link). |
| Empty state | `empty(title, hint, icon_name=None, action_label=None, action_href=None)` | A dashed frame with a sentence saying what will appear here and why it is empty, and optionally one link to where the person can find out more. |
| Toast | `toast(message, tone="green")` | Top centre under the top bar, an ink border and the dialog shadow, auto-dismiss 4 s, for the result of an action. |
| Timeline | `timeline(items)` | Conversation page: the Conversation's mails in time order, in one column on a dashed line, each entry with a square marker. Inbound Mail: amber marker and rim (a synthetic one from the dev tool carries an amber "Simulated" chip). Agent Reply: green marker and rim, with its intended and actual recipient and its delivery state chip (Sending blue, Sent green, Refused amber, Unconfirmed amber — the send may or may not have happened, it is never retried —, Failed red). A reminder carries a blue "Reminder" chip, the summary sent again by the timer pass a blue "Summary sent again" chip. Events sit between the cards on a dashed sheet, each with an icon, a chip and one sentence: Stalled (alert icon, red chip and wash: "No answer from the Sender for too long … A person follows up"), Skip time (skip icon, amber "Simulated" chip, how many days). The kind is always written out ("Inbound Mail", "Agent Reply"). Bodies are shown as escaped plain text, including the test-mode banner, and stop at 82 characters per line. |
| Card | `<li class="stack__item card">` | An item in a list (Outbound Requests): paper with a quiet border; a head row with an icon and title, chips, secondary meta and an optional action on the right; details below. `card--amber` / `card--red` add a 5px rim on the left for an item someone must check by hand. |
| Outbound card | `outbound_card(o, open=False, conversation=False)` (in `outbound.html`) | One Outbound Request on the Outbox and the Conversation page: target, a Stubbed (sand) or Real (amber) chip and, for a Real Salesforce Case, its state chip with one sentence: Sending (blue, "being created in Salesforce now"), Sent (green, "Case <id>"), Retrying (amber, "attempt N of 6 failed (reason); tried again from <time>"), Failed (red, "failed after N attempts (reason): create the Case by hand"), Unconfirmed (amber, "cut off while being created: check in Salesforce whether the Case exists; it is not created again"). Failed for good and Unconfirmed get the card's amber or red rim. The payload sits behind a disclosure; `conversation=True` links the Conversation. |
| Disclosure | `<details class="disclosure">` | Long secondary content (a payload) behind a "Payload" summary; the first item in a list may start open. |
| Note | `<div class="note tone-…">` with `note__icon`, `note__label`, a paragraph | A short message in a family's wash with a caps label: "Why a person", "Waiting point", an estimate. The older `<div class="callout callout--amber">` (a one-paragraph message above a page's panels, with an icon) has the same look. |
| Payload | `payload(text, mode=None)` | Monospace block on sunk paper, always escaped. `mode` `"Stubbed"` or `"Real"` adds the chip; in a card the chip sits in the card's head instead. In a card, long lines wrap (a Salesforce Case's Description is one long line), so a card never widens the page. `None` for a message shape (field names and types only). Elsewhere it scrolls sideways inside its own block. |
| Confirmation dialog | `confirm_dialog(label, action, csrf_token, message, confirm_label, kind="primary", id=None, open=False, fields={}, trigger_kind=None, icon_name=None)` | The one confirmation dialog, for destructive or outward actions, for settings that change how the system behaves (the daily language-model limit) and for developer tools (Skip time, Send a burst of test mail, Remove burst mail). A `<details>` element: its summary is the trigger button (styled `trigger_kind`, default `kind`, with an optional icon; pressed while open); opened, a panel with an ink border and the dialog shadow states exactly what will happen and holds the form with the confirming button (`kind`) and Cancel. Hidden form fields come from `fields`; extra visible fields (e.g. an optional reason, the new limit) from `{% call %}`. `open=True` renders it open, used when the server rejected the input so the error shows next to the field. Works without JavaScript; Escape and Cancel close it and return the focus to the trigger (`static/js/app.js`). |
| Budget meter | `budget_meter(spent, limit, share, reached, warning)` (in `cost.html`) | Today's language-model spend against the daily limit: a full-width bar with an ink outline (green; amber from 80 %; red once reached) and "≈ $x of $y today (n %)", the amount large and heavy. The bar is decorative, the words carry the value. A native `<progress>`, so no inline style. |
| Bar list | `bar_list(days, label)` (in `cost.html`) | A small bar chart made of rows: the day, a bar relative to the highest day (blue; today green), the amount right-aligned in tabular figures, "–" for a day without calls. Oldest first. Native `<progress>` bars (strict CSP: no inline widths). |
| Stat | `stat(label, value, sub=None)` (in `cost.html`) | One figure as a metric tile inside a `<dl>`: a caps caption, the value in bold, a secondary line (tokens, a date). Used in a grid of 2–5. |
| Metric tile | `<div class="tile tile--…">`, `ALC.Tiles` | A small figure with a caps caption and a family-coloured rim on the left; above a stage it ticks to a new value and flashes green once when it changes. |
| Diff | `diff_side(side, empty_label="")` | One side of a word diff (`alc.domain.knowledge.word_diff`) inside a `.diff` grid of rows (label, Current, Proposed). Removed words: red fill and struck through on the Current side; added words: green fill and underlined on the Proposed side; each also carries a visually hidden "[removed: …]" / "[added: …]" marker, so the change is never colour-only. Below 860 px each row stacks, with Current and Proposed labels. Text is escaped. |
| Scaling strip | `_scaling_strip.html` | Architecture page, under the summary: "Worker scaling". A status phrase (Scaling up: 3 of 4 replicas ready, At the floor of 2, Scaled to zero, …), five numbers as `stat`s in a `<dl>` (Running, Wanted, Floor, Ceiling, Waiting; "–" when unknown) and two sparklines for the last 10 minutes (Waiting in the queue in blue, Running Workers in green, each with its peak). Sparklines are SVG polylines in a 240 × 48 box on sunk paper; no chart library, no inline style. Refreshed out of band with the diagram. |
| Sparkline | `<svg class="spark__chart">`, `ALC.sparkline(svg, points, opts)` | One series as a line over a wash, the last value labelled, a hover readout of the nearest point; optionally stepped, with a dashed guide. Its text alternative is the `aria-label` of the figure and the same numbers in tiles. |
| Stage, step rail, step panel | `stage(description, legend=[])`, `step_rail(title="Steps")`, `step_panel(steps=[])`, `scene_data(document)`, `stage_scripts()` (in `stage.html`) | The parts of a step-through page. See "Stage, step rail, step panel". |
| Component list | `<ul class="complist">` | Live view: one row per component with its name, a figure and its status (shape and word). |
| Pick list | `<ul class="picklist">` with `picklist__item` links | A short list to pick one thing from (the Agent page's recent Conversations): the name in bold, a chip, a quiet line below; the whole row is the link. |
| Marks | `<span class="mark"><span class="mark__dot mark-…">` | What a step of the agent does besides its main job, as in the scene's tags: a small coloured dot and the words (language model lilac, Agent Reply green, hand-over red, waits amber, reads blue). Never the dot alone. |

### Tables

A table is for scanning, so it must hold still and line up.

- **Fixed columns.** `extra_class="table--fixed"` gives each column a set width through a `col-…` class on its header; one column takes what is left. A refresh then never shifts the layout.
- **Truncate, never wrap.** A long value ends in an ellipsis (`table__ellipsis`). The full value is the native tooltip on hover and appears below the row while the row has keyboard focus.
- **Two lines at most per cell.** The main value in semi-bold, and under it one secondary line (`cell-sub`) in 12px muted text: the Sender's address under the name, the exact time under the relative one.
- **Time is relative and exact.** "4 min ago" first, `02.12.2026 13:51` beneath it, both from the server (Europe/Berlin).
- **Row states.** Hover and keyboard focus put the row on sunk paper and underline its link; focus draws the ring around the whole row; a selected row has the green wash.
- **Sticky header.** `sticky=True` keeps the header row in view under the top bar while the page scrolls.
- **Narrow screens.** In a `table--stack` table, columns marked `hide-narrow` drop out below 1180 px and their value moves under the main one (`show-narrow`); in any other table they drop out below 860 px. Below 640 px a `table--stack` table turns each row into a small card.
- **Live lists keep their place.** A row link has an `id`, so htmx restores keyboard focus after the 10-second refresh.

### Stage, step rail, step panel

A step-through page explains one thing in numbered steps: an isometric scene in the middle, the steps on a rail under it, and the current step in words on the right.

- **Lesson frame** (`panel lesson`, `lesson__head`): crumbs and, where the page has two views, a segmented switch on the first row; the title; one muted line saying what the page shows.
- **Stage** (`stage(description, legend)`): the framed scene. Metric tiles lie over its top left and wrap onto further lines rather than run under the controls, which lie over its top right (Zoom, Replay, Pause; 32px buttons; icons only up to 1180px); the legend lies over its foot on a strip of the stage's paper, so a zoomed-in map never shows through its words. The camera leaves room for as many lines of tiles as there are. The scene is one `role="img"` whose `aria-label` is `description`, one sentence. While paused a "Paused" chip shows. Without JavaScript the stage says that the picture is drawn by a script and that the steps are listed beside it.
- **Step rail** (`step_rail(title)`): one numbered item per step, a button named "Step n: title" with `aria-current="step"` on the current one. Done steps are joined by an ink line; the current number is green with a hard shadow; a step may carry an amber (waiting) or red (hand-over) tone. Click to jump. Above 10 steps the rail is dense; up to 1180px only the current label shows.
- **Step panel** (`step_panel(steps)`, in the `aside` block): "Step n / m" and a kind chip, the title, one or two sentences, facts (key and value), what changed (`+` added, `~` changed with the old value struck through, `−` removed), an optional note, then Back and Next ("Next: <the next step>", "Start again" on the last) and the key hints. It is an `aria-live="polite"` region, so each step is announced. Rendered by the server it lists every step's title and text, so the content is there without JavaScript.
- **Keys.** ← → step, Home/End first/last, R replay, Space pause (when focus is not on a button, link or field, which keep their own Space), F zoom. Keys do nothing while the search palette is open.
- **The data contract.** A page describes its scene and steps as one `SceneDocument` (`src/alc/web/scene.py`): objects, edges, metric tiles, legend, and steps whose `state` is complete (everything shown at that step). `scene_data(document)` renders it as `<script type="application/json">`, which the Content-Security-Policy does not treat as script; `json_island` escapes `<`, `>` and `&`, so no value can end the element. `static/js/stepthrough.js` reads it and writes every string with `textContent`. `SceneDocument.to_dict()` refuses a document that would not draw (unknown ids, kinds, palettes, an edge that leaves the grid axes, a callout longer than 28 characters), so a broken scene fails in a test. **Free text from a mail never goes into a document**: structured values and glossary terms only; where a changed field holds mail text it arrives as "hidden (N characters)".
- **Notes, links, the unchanged line.** A step may carry several notes (`Step.note`, `Step.notes`): a caps label, one sentence, a one-character badge, optionally a state chip beside the label (an Agent Reply's send state) and the amber "Simulated" chip (a developer tool made it). `Step.unchanged` says in words that nothing changed; `Step.links` are buttons to pages of this app (paths only). The server renders every step in full with `step_details`, which is what a reader without scripts gets; with scripts only the current step shows (`@media (scripting: enabled)`), and if the scene cannot be drawn the list stays (`is-plain`).
- **A live scene** is a scene without steps (`SceneDocument.state`, `stage(…, steps=False)`): Pause only, no Zoom and no Replay, its own height (`stage--live`). What it shows beside it is ordinary HTML (a summary line, a component list).
- **Live refresh.** A page that changes while it is open puts `live_refresh(url, seconds)` next to its scene: a hidden element that htmx fills every few seconds. The response carries the data as JSON in the text of one hidden element (`scene_update`; not a `<script>` data block, because htmx removes every script from what it swaps in while `allowScriptTags` is off) and, out of band, the HTML fragments beside the scene. `stepthrough.js` applies the data to the running scene (`Scene.render(state, {keep: true})`): packets whose description did not change keep running, the camera stays, nothing restarts; only what differs is animated. **The SVG is never swapped.** The keys of an update: `state` and `tiles` (a live scene), `once` (packets that cross once: a Conversation took a transition), `steps` (a step-through whose steps changed or grew: the reader keeps their step; someone on the newest step follows to the new newest one). A response with status 286 ends the polling (an ended Conversation). A failed refresh shows the `stale-note` of the surrounding `data-live` element.
- **A state may recolour an object** (`SceneState.pal`: object id → palette) for what an object is right now: a Worker replica that is Starting (amber), Stopping (sand) or offline (red); an added replica (blue) in the Scaling demo.
- **Scene-layout tests.** `layout_problems(document)` (`scene.py`) names objects that touch, a line through an object and lines that share a stretch without leaving the same object or arriving at the same one. `tests/test_scene_layout.py` asserts it is empty for every page's scene and that every node, transition and connection of the model behind a scene is on it.
- **A page that uses it** extends `base.html`, puts `stage_scripts()` in the `scripts` block, sets `content_class` to ` content--steps has-stepper`, renders `stage(…)`, `step_rail(…)` and `scene_data(…)` in a `panel lesson`, and `step_panel(…)` in the `aside` block. `templates/dev_scene.html` (served at `/dev/scene` with developer tools on) is the worked example, drawn from synthetic data.

## Illustration system

All drawings are generated by `static/js/scene.js` from a scene document; there are no image files. Geometry, layout and timing are pure functions in `static/js/scene-core.js` with unit tests in `tests/js/` (`node --test tests/js`; `tests/test_js.py` runs them with the Python suite).

**Grid.** One grid unit is 44px along an axis. A point `(x, y)` on the ground maps to screen `((x − y) · 38.1, (x + y) · 22)`: x runs down-right, y down-left, true 30° isometric. Height is plain screen pixels upward. The faint floor grid is an SVG pattern of one-unit rhombi, so it pans and zooms with the camera.

**Object kit** (`kind`):

| Kind | Drawing | Used for |
|---|---|---|
| `box` | a block with three faces (top lightest, left mid, right strongest), softly rounded silhouette, an upright line icon on the top face | ALC's services and the agent's steps |
| `external` | a smaller block on a low dashed platform | systems outside ALC; `dashed` also dashes the block: Stubbed |
| `pad` | a flat tile | a waiting point (dashed), end states, the Worker's base plate |
| `tile` | a small block, usually `lift`ed onto a pad | one Worker replica |
| `cyl` | an upright cylinder with two bands | the database |
| `queue` | a long low block with places that fill with small mail tiles | the queue; a state's `slots` shows its depth |
| `person` | a pawn on a round mat | Sender, Zentek staff |
| `screen` | a window standing on a base | the Web interface |

**Around the objects.** A *tag* (nameplate) at the object's front corner: one or two centred lines (a label longer than 12 characters breaks once at the space nearest the middle), never wider than its text, sized from the character count (7.82px per character at 13px) instead of measured, with optional *marks* (small coloured dots with a tooltip: language model lilac, sends an Agent Reply green, may hand over red, waits amber, reads blue) and, in a Live view, a status shape. A *callout*: a small rectangular note above the object (or below its tag), one per step, a short phrase of at most 28 characters derived from a value (a count, a wait, a state), never free text. A *focus ring*: a green rhombus on the ground under the current object. *Edges*: lines along the two grid axes with rounded corners and an arrowhead, in three states: active (ink), past (dashed grey), possible (faint dots); an edge of kind `stub` is dashed. *Packets*: a small envelope for mail (Inbound Mail amber, Agent Reply green, Stubbed dashed sand, failed red), a dot for a lookup or a value moving on (read or write blue, language model lilac).

**Palette per component type.** ALC's own services green; agent steps blue; waiting and Inbound Mail amber; the language model lilac; Scheduler and KEDA peach; the database blue; Stubbed sand with a dashed outline; hand-over red; `paper` for neutral carriers (the queue, the Web window, the Worker's base plate). Anything not yet reached in a run is a *ghost*: paper fills, grey outline.

**Adding an object.** Add one object to the page's document, for example `SceneObject("ocr", "box", 7, 3, "lilac", "Text reader", "spark")`, and an edge `SceneEdge("worker>ocr", "worker", "ocr", via=((7, 0),))` (`via` lists the corners; every segment stays on one axis, which `problems()` checks). Then name it in a step's `show`. A new shape is one function in `KINDS` (`scene.js`) built from `prism()`, plus its default size in `DEFAULTS` (`scene-core.js`) and its name in `KINDS` (`scene.py`). A new icon is one path in `ICONS` (`scene.js`) drawn in an 18px box around the origin, plus its name in `ICONS` (`scene.py`); `tests/test_js.py` fails when the two lists differ.

**Layout rules** that keep a scene clean: at least 3.6 units between neighbours; lay a flow out as a zigzag (alternate +x and −y hops) so it reads left to right; give parallel lines their own lane 1.8 units from any object; keep a scene under about 60 objects and split it rather than shrinking it.

**Camera.** The viewBox is fitted to what is visible, leaving room for the tiles above and the legend below, capped at a maximum zoom. When the whole scene would be drawn below half size (a phone, or a large graph on a laptop) the camera follows the current step instead: it frames the focused objects and where the move came from, at no less than 72 %. The Zoom button (key F) switches between following and the whole map. If the step and where it came from do not fit together at that size, the camera frames the step alone. A live scene has no step to follow. Up to 860px its tiles (three to a line) and controls stand above the picture and the picture shows the whole map small, without name tags, callouts or legend; a line under it says that names and statuses are on the page below. The Enlarge button (four corners, `aria-pressed`) switches to a readable width with tags and legend that scrolls sideways inside its frame, and back.

## Motion

Motion explains order: what arrived, then how it is connected, then what moves along the connection. Nothing moves for decoration.

**Choreography of one step**, in order:

1. 0 ms: the rail advances, the step panel's items enter top to bottom (`--dur-enter`, `--stagger` apart), changed tiles flash once and their numbers tick (700 ms).
2. 120 ms: new objects drop in (fade, 18px fall, scale from 0.86, `--dur-pop`, `--ease-pop`), 70 ms apart; their tags follow 160 ms later. The camera starts re-framing (`--dur-camera`).
3. 380 ms: the step's lines draw from source to target (`--dur-draw`); the arrowhead appears as the line arrives. Earlier lines turn dashed.
4. 420 ms: the focus ring grows under the current object.
5. 520 ms: the callout pops.
6. 760 ms: packets start travelling and keep looping while the step is shown.

**Replay** (R) snaps back to the previous step's state and plays the step again. **Pause** (Space) freezes everything: one clock (`ALC.Clock`) owns every Web Animations API animation and every frame-driven tween of a scene, so pausing it pauses all of them. Going back plays no entrance for things that were already there. Nothing flashes more than once per step.

**Reduced motion** (`prefers-reduced-motion: reduce`, or `?motion=reduce` for testing): a step switches instantly to its final state, the camera jumps, numbers do not tick, tiles do not flash, and no packet is created at all. CSS transitions and animations are cut to 1 ms. The node graph shows no travelling dots; arrowheads show direction.

**How it is implemented, and what the Content-Security-Policy allows.** The app sends `default-src 'self'; script-src 'self'; style-src 'self'; …`.

- Blocked, and not used anywhere: `style="…"` attributes in markup or in strings turned into markup, `<style>` blocks, inline `<script>` (a `type="application/json"` data block is not script), inline event handlers, `eval`.
- Allowed and used: stylesheets and scripts from the same origin; classes; SVG geometry and presentation attributes set with `setAttribute` (`transform`, `d`, `points`, `viewBox`, `display`, `opacity`, `clip-path="url(#…)"`, `fill="url(#…)"`); the Web Animations API (`element.animate`); CSS transitions and keyframes from the stylesheet.
- So positions come from SVG attributes, colours from classes, movement from `element.animate` and from the `requestAnimationFrame` clock that writes attributes. The scripts never use `innerHTML` and never write a style (`tests/test_js.py` checks).

**htmx and a running scene.** Swapping a fragment replaces DOM nodes, which would stop a running animation and restart the scene. Rule: htmx never swaps a scene's SVG or its stage. A live view delivers data only (a hidden element or a data block, or `hx-swap="none"` with an event) and the script renders the new state with `scene.render(state, { animate: true })`, which animates only what changed.

## Status vocabulary

A component's health has four states, decided by the domain (`alc.status.components.STATES`): **Online**, **Degraded**, **Offline**, **Unknown**. Each has its own shape (circle, triangle, square, hollow ring), a 1px ink outline, its colour, and its word next to it wherever there is room (in a scene tag the word is the shape's tooltip and is repeated in the list beside the stage).

**Stubbed** is a fifth word the interface may show in the same place, and it is **not a health state**: it is what a Stubbed target (MyNature, Zentek Connect, a Salesforce Case while its switch is off) shows in a Live view where a health state would be, because nothing is sent to it and so there is nothing to be healthy or not: "Stubbed: recorded, not sent". Its shape is a dashed ring in sand. Rules:

- It is derived at presentation time from the target being Stubbed (ADR-0004). The domain keeps computing the four states; nothing stores, counts or alerts on "stubbed", and a summary of health ("9 online, 1 degraded") never includes it.
- It is only ever shown for a target whose mode is Stubbed. A Real target that cannot be reached is Offline or Unknown, never Stubbed.
- `status("stubbed")`, the scene's `status` map and `STATUSES` in `src/alc/web/scene.py` accept it; `alc.status` does not.

## Fixed tone mapping

| Category (a square tag) | Tone | | Draft State (a pill with a dot) | Tone |
|---|---|---|---|---|
| New Order Request | green | | Resolving Customer, Collecting Details | blue |
| Order Change/Cancellation | lilac | | Awaiting Confirmation | amber |
| Reklamation | peach | | Confirmed | green |
| General Inquiry | blue | | Declined | sand |
| Not Relevant | sand | | Stalled | peach |
| | | | Handed to Human | red |

An Inbound Mail without a Category shows the outlined chip "Unclassified"; a Sender's reply inside a Conversation shows the sand tag "Sender reply". Outbound Request mode: Stubbed sand, Real amber. Delivery state of an Agent Reply: Sending blue, Sent green, Refused and Unconfirmed amber, Failed red. The mappings live next to the domain (`category_tone`, `draft_state_tone`, `reply_state_tone`, `outbound_state_tone`), which name sand `neutral`.

## Pages

Every page renders in the shell and in this design language. Four pages are scenes: the Agent overview and Architecture — Live are live scenes; an Agent run, the Architecture walkthrough and the Scaling demo are step-through pages.

- **Sign in.** The brand mark above one centred panel with an ink border and the dialog shadow; under it one line saying who the tool is for and that sign-ins are recorded. Beside it (above it below 1000px) a small decorative scene, a mail on its way through ALC (`static/js/login-scene.js`): `aria-hidden`, no information lives in it, still under reduced motion.
- **Inbox** (What came in?). In the head of the "Inbound Mails" panel a filter row (All, Needs a person — Handed to Human, Stalled, or waiting on an unconfirmed reply —, Waiting for Sender, Confirmed), a summary line (how many Inbound Mails, how many Unclassified, how many need a person; that count, the filter's count and the navigation tree's count all use the one rule the view lists by, `alc.db.conversations.needs_a_person`), under "Needs a person" an amber callout when Salesforce Cases need checking by hand (failed for good or unconfirmed, with a link to the Outbox's Salesforce filter), and one table: Received, Sender, Subject, Category, Draft State, Confidence. A row opens its Conversation when it has one, otherwise the Inbound Mail.
- **Inbound Mail.** The mail text on a paper sheet with an amber rim on the left, capped at `--measure`; Classification and Details as side panels on the right that stay in view while the text scrolls. Below 1180 px the panels stack above the text. "Back to Inbox" is the page head's one action.
- **Conversation** (What is this Order Draft?): crumbs, the title with the thread token, and the actions "Back to Inbox", "Mark as incorrect" and, as the primary one, "See how the agent handled this" (the Agent run of this Conversation). In the centre the **Timeline** (the head counts Inbound Mails and Agent Replies, oldest first) and under it **Outbound Requests** ("What would have been sent": `outbound_card`s, or an empty state). In the context panel, which scrolls with the page (`content__aside--flow`): **Order Draft** — the Draft State chip, then one note: "Why a person" (red) with the hand-over reason for a handed-over draft, "Stalled" (peach), or "Waiting for the Sender" (amber) with since when and when the reminder and Stalled follow — and the fields as stacked rows (`meta meta--rows`; "Not resolved yet" for a Customer or Location the agent has not resolved). With developer tools the panels "Simulate Sender reply" and "Skip time" follow there, each with the amber rim and the "Developer tool" chip; every "Skip time" amount sits behind the confirmation dialog, which says what the scheduler will then do.
- **Outbox** (What would have been sent?): Outbound Requests newest first with the target filter in the head of their panel and a summary line, each an `outbound_card` (target, Stubbed or Real, a Salesforce Case's state, time, a link to its Conversation and its payload); the summary line adds "N Cases to check by hand" in red with an alert icon when there are any; a second panel lists Agent Replies in a fixed-column table with a sticky header (time, Conversation, subject, intended and actual recipient, state chip) and counts the ones not confirmed as sent.
- **Agent** (`/agent`: How does the agent work, and where is each Conversation?): a lesson frame with the live summary line (in progress, waiting for the Sender, ended per end state) and a live scene of the Order Draft loop, generated from the compiled LangGraph (`src/alc/web/agent_scene.py`; a node or transition missing from the page fails `tests/test_agent_page.py`). A callout on a step says how many Conversations are there now ("3 waiting" in amber on the waiting point is the prominent one); the tiles above repeat the totals; a blue dot crosses a line once when a Conversation took that transition since the last refresh. The context panel lists "Recent Conversations" as a pick list; "What each step does" (label, description, marks) follows below.
  The overview continues with **Language-model cost** (issue #12): "Today" (a budget meter, tokens against the token cap, calls, a status line once 80 % is used or the budget is reached), under it four stats in one row (last 7 days, last 30 days, total since recording began, per Conversation; two to a row up to 1000px), "Last 14 days" as a bar list, "By purpose" as a compact table, the most expensive Conversation, and "Daily limit" with the confirmation dialog that changes the limit and the token cap. Amounts are estimates and say so ("≈").
- **Agent run** (`/agent?conversation=<id>`: How did the agent handle this Conversation?): a step-through page. The scene is the same map; the path taken is in ink, what was not reached is a ghost, the current step has the focus ring, and a packet runs along the line just taken (an envelope when a mail from the Sender started the step, else a blue dot). The rail is the steps the Conversation actually took (step log, checkpoint history, timer rows), then "Ended: <Draft State>" once it ended. The step panel: the step's description; facts — Started by (New Inbound Mail, Sender reply, Retry, Timer), Because (why this transition), At, Took or Waited (plus skipped days, "simulated"), Model (tokens · ≈ cost, or "not used in this step"), Knowledge (title and version), Then; notes — a gap in the step log (amber), "Why a person" (red) on the step that hands over and on the end, each Agent Reply (which kind, its send state as a chip, never its text), the waiting step's markers (reminder, Stalled, Salesforce Case, "Skip time" with the Simulated chip) and the waiting-point note; then "What changed in the Order Draft" (field: old → new). Only resolved directory values and fixed vocabularies are shown; anything taken from a mail as free text is "hidden (N characters)". The tiles count step, elapsed time, Agent Replies, tokens and cost up to the current step. The head carries the Draft State chip, where the Conversation is now, the total cost, its Feedback Cases with "Mark as incorrect", and the notes "Only the latest steps are shown" and "Step log only". While the Conversation is going the steps are refreshed every 5 seconds and new ones append; once it ended the page stops asking (`data-final`, status 286). A Conversation without any step history shows the map with where it is and an empty state.
- **Knowledge** (What does the agent know?): a filter row switches between Entries and Proposals (with the open count). Entries: a search over title and text, then a table (title, kind chip, applies to, status chip with an amber "Not yet searchable" chip while the worker has not embedded the current version, last changed, "used N times" in the last 30 days). With no entry at all, the empty state explains what Knowledge Entries are for and offers "Create the first entry". An entry's page shows its text, details, Archive/Restore and the version history (every version, newest first, each expandable). The create/edit form has title, text (with a character count up to 2000), kind and applies-to; a save that races another edit answers "Someone changed this entry while you were editing" and keeps the text. Proposals: each open Knowledge Proposal shows source, the rationale under a caps label and the diff as two boxes side by side (`diff--sides`: "Current (version N)" on sand, "Proposed" on green, each field named inside its box; "No entry yet" on the Current side of a new entry; one column with row labels up to 860px), then Approve… (primary) and Reject… (quiet, optional reason), both behind the confirmation dialog; the panel head says that a proposal changes nothing until a person approves it; decided proposals stay listed below with decision, reason and who decided. Entry text is always escaped plain text. Below the entries, **Embedding model**: whether the embedding model is used now (online status, or degraded "Not used until <time>" with the reason and "Knowledge search uses titles only meanwhile"), the last check in plain words ("Available (HTTP 2xx)", "Refused by OpenAI (HTTP 4xx): this API project may not use the embedding model", "Failed (HTTP 5xx | timeout)", or a pending request) and "Check again now" (secondary, busy state while it waits up to 20 s for a worker's answer; CSRF, audited). Layout follows the rest of the app: a page head with "New Knowledge Entry" (plus icon) on the right, fixed-layout tables with a sticky header that stack into cards on phones, open proposals as raised cards (`stack--cards`, book icon in the title) with the diff on a recessed sheet, empty states with an icon and one action, and running text (entry text, rationale, the form) stopping at `--measure`.
- **Feedback** (What did the agent get wrong, and is it fixed?): a page head, then the Benchmark panel, then the "Feedback Cases" panel: two filter rows stacked (status with counts; stage) and the cases in a fixed-column table with a sticky header that stacks into cards on phones (case id with the flag icon, reported — relative and exact time —, stage, what was wrong, status chip with "Being pseudonymised" or a red "Blocked" chip, latest Benchmark result chip). Empty states carry an icon and one link (to the Inbox, or back to the open cases). "Mark as incorrect" (quiet, flag icon) sits in the page head of an Inbound Mail and of a Conversation, and in the run meta of the Agent page's Conversation view, which also lists that Conversation's Feedback Cases with their status chips (or "No Feedback Case yet"). It opens a two-step form: choose what was wrong (choice list; for a Conversation also which mail), then what would have been right for that stage (expected Category; the candidates the agent saw plus "None of these" and "It should have been unclear"; only the order details that were wrong; whether it should have asked; the reply's meaning) and an optional note (character count up to 500). A case page shows only pseudonymised text: what went in, knowledge and prompt versions, then "What the agent did" next to "What would have been right" using the diff (labels "What the agent did" / "What would have been right" when stacked below 860 px), the latest Benchmark result per field; its page head holds Mark addressed… (secondary, check icon) or Reopen…, Dismiss… (quiet, archive icon; a reason chosen from a fixed list, never free text; a danger button inside), Mark addressed… only on an open case and Back, each behind the confirmation dialog; a status change shows as a callout. While a case is being pseudonymised the page refreshes itself every 3 s. The Benchmark panel, first on the page, has Run Benchmark… (the confirmation names the number of cases, the expected model calls and that they count against today's budget), a progress bar (the budget meter's bar) while a run is queued or running (refreshing every 3 s), four stat tiles for the latest finished run (cases handled correctly "passed / scored" with the run's time, score, change against the run before, regressions — red when there are any; two to a row on phones), and the history as a fixed-column table: score as "passed of scored · %", an amber "Stopped: daily budget" chip with "N of M scored, K not replayed" for a run the budget ended, change against the baseline run, regressions as a red chip with the case ids on a red-tinted row, the estimated cost ("not recorded" for a run replayed on a developer machine), and a "What-if" chip for runs with open proposals or working-copy prompts.
- **Architecture — Live** (`/architecture`): a lesson frame with the switch Walkthrough / Live / Scaling demo, the status summary line and a live scene of ALC (`src/alc/web/system_scene.py`, from the system graph `alc.status.graph`): each component with its status shape in its tag (Stubbed order targets show the presentation-only "Stubbed"), one block per Worker replica on the Worker's base plate (green; Starting amber, Stopping sand, offline red; at most nine are drawn, more are counted), the queue's depth as a callout and as mail tiles on its places, packets on lines whose both ends are online (faster while mail waits), dashed lines for what is only recorded, the Kubernetes API beside the Web and the Scheduler's own connections. The context panel lists every component with what it reports and its status, replicas one per row. Below: the "Worker scaling" strip (status phrase, Running / Wanted / Floor / Ceiling / Waiting as `stat`s, two 10-minute sparklines), with developer tools the burst tool beside it, "What travels on each line" (one disclosure per connection with the shape of its payload: field names and types, never values) and "What each component does". Refreshed every 5 seconds through data.
- **Architecture — Walkthrough** (`/architecture/walkthrough`): a step-through page on the same map, thirteen steps, one component per step with a mail travelling to it and two sentences. Statuses are those of the moment (refreshed every 10 seconds): the step of a component that is degraded or offline has an amber rail tone, a "Status now" fact and a "Right now" note. The last step recaps and links to Live.
- **Scaling demo** (`/architecture/scaling`): a step-through page on a small map (burst tool, queue, KEDA, Worker replicas, database) with two charts under the stage (waiting, replicas), six steps: idle at the floor, send a burst, the queue fills, Workers scale up, the queue drains, scale back down. Without developer tools, or before a burst was sent, it plays a **recorded sequence**: a sand "Recorded sequence" chip in the head, "recorded" in a tile and a note in the first step say that the numbers are invented. With developer tools the burst tool shows at step 2; sending a burst returns to the page with a blue "Observed now" chip: every step then shows what the queue and Kubernetes report, the charts show the Scheduler's samples, and the page moves on to the step whose stage is observed (waiting mail; fewer replicas ready than Kubernetes asks for or than the scaling rule will ask for at this queue depth — from a floor of 0 KEDA first asks for one Worker —; all ready and draining; empty). Next and Back always work. "Replay a recorded burst" (developer tools) plays a fixed recording of nine samples through the same observed mode, one sample every five seconds, under an amber "Replayed recording" chip: the later steps can be watched and checked without a cluster, and nothing in it is a measurement.
- **Errors.** One centred panel: an icon, what happened, what to do next, one button. An address that leads nowhere shows "Page not found" in the shell to a signed-in person; the API, htmx requests and visitors who are not signed in get the plain answer.
- **Scene kit demo** (`/dev/scene`, only with `DEV_TOOLS_ENABLED`): a step-through page drawn from a synthetic scene document, with a "Developer tool" chip. It exists to show the kit running in the shell under the real Content-Security-Policy; every figure on it is invented.

## Behaviour

- **Feedback within 100 ms.** Buttons show a busy state while an htmx request runs (`htmx-request` class, styled in `components.css`); never a blocking spinner over the page. htmx is configured with `includeIndicatorStyles: false` (the `htmx-config` meta tag in `base.html`) because it would otherwise inject a `<style>` element, which the Content Security Policy blocks. A plain form marked `data-busy-on-submit` shows the same busy state on its submit button until the next page arrives.
- **Live parts** refresh with `hx-trigger="every Ns"`: status and the Agent page 5 s, lists 10 s, the tree's counts 20 s. A refresh must not move anything that did not change: lists swap their rows, the tree swaps numbers only, and a scene is updated through data (see "Live refresh" under "Stage, step rail, step panel"). A part that cannot refresh keeps what it shows and says so (`stale-note`).
- **A refresh never restarts a running animation.** htmx does not swap a scene; see "Motion".
- **Destructive or outward actions** (approve a Knowledge Proposal, skip time, anything that triggers a Real Outbound Request) ask for confirmation in the inline confirmation dialog, which states exactly what will happen.
- **Mail content is untrusted.** It is always rendered escaped as text, never as HTML, and never re-flowed in a way that changes it (no automatic hyphenation). It never reaches a scene document, the search palette or the navigation tree.
- **The static demo** (`demo/`, README "Demo") changes no template. The build puts the existing `chip` in the top bar in place of "Sign out": amber, "Demo – Daten sind simuliert". A write in the demo is answered by `demo/static/demo.js` with an amber `toast` that disappears after 4 s, and no request is sent.
- **Errors** say what happened and what to do next, in one sentence. No stack traces, no codes alone. Example: after five failed sign-ins in 15 minutes the login form answers "Too many failed sign-ins. Wait 15 minutes, then try again."

## Accessibility

- **Contrast.** All text pairs meet WCAG AA: `--ink` and `--ink-2` on any paper or pastel step; `--ink-3` (muted) only on paper, raised or sunk paper and the `100` washes, never on a `200`/`300` fill. Coloured text uses the `deep` step of its family on that family's wash.
- **Never colour alone.** Draft States carry a dot and words; Categories are words in a tag; statuses have a shape and a word; scene lines differ by dash pattern as well as colour; a diff marks removed and added words with hidden text.
- **Focus.** A 2.5px blue (`--focus`) outline with a 2px offset on every focusable element, 7.3:1 against paper.
- **Keyboard.** Everything is reachable in order: the "Skip to content" link (the first stop on every signed-in page), the top bar, the tree, the content. The tree is a `<nav>` landmark and the page has one `<main>`. Step-through keys are listed under "Stage, step rail, step panel". The search palette keeps the focus while open and returns it on close. A region that scrolls sideways (the node graph on a narrow panel) is focusable so it can be scrolled by keyboard.
- **Screen readers.** Live regions use `aria-live="polite"` (the step panel, summaries, character counts, toasts). A scene is one `role="img"` with a sentence describing it, because everything it shows is also in the step panel, the tiles and, in a Live view, the component list. SVG tooltips (`<title>`) on marks and status shapes are not reachable by keyboard, so the legend and the list beside the stage always explain them.
- **Targets.** Buttons are at least 32px high, primary ones 38px; Back/Next on phones are a fixed 38px bar; below 1180px a tree folder's toggle is 32px wide.
- **Motion.** Everything honours `prefers-reduced-motion` (see "Motion"). Nothing pulses or loops outside a scene.
- **Zoom and reflow.** No horizontal page scroll at 390px; text sizes are in rem.

## Third-party assets

| Asset | Files | Source | Licence |
|---|---|---|---|
| JetBrains Mono 2.304 (Regular, Medium, SemiBold, Bold, ExtraBold) | `static/fonts/JetBrainsMono-*.woff2` | the JetBrains Mono project repository, tag `v2.304`, `fonts/webfonts/` | SIL Open Font License 1.1, text in `static/fonts/LICENSE-JetBrainsMono-OFL.txt` |
| htmx | `static/js/htmx.min.js` | the htmx project | text in `static/js/LICENSE-htmx.txt` |

Nothing else: no icon set, no image, no CDN. All icons, the brand mark, the favicon and every illustration are drawn for ALC.

## Checklist for every UI change

- [ ] Uses existing component macros; any new component is added to this document. A macro that other pages use keeps its name and parameters.
- [ ] No raw colour, shadow or duration outside `tokens.css`; the token tables here still equal `tokens.css`.
- [ ] No inline style, no `<style>`, no inline script, no inline handler: the page works under the Content-Security-Policy (check the browser console).
- [ ] A hard shadow only on things you can press, a dialog or the current item; one hard-shadow level per nesting depth.
- [ ] Labels use glossary terms.
- [ ] Nothing is shown by colour alone.
- [ ] Empty, loading and error states exist.
- [ ] Works by keyboard, with reduced motion (a step-through shows each step's final state at once), and at 1180, 860 and 390 px width without horizontal page scroll.
- [ ] Wide screens (1920 px) are neither stretched nor empty; no line of running text is longer than `--measure`.
- [ ] A scene document holds structured values and glossary terms only: no mail text, no free text from a Sender.
- [ ] `scripts/browser-check.py` passes against a running instance with data in it: every page loads in headless Chrome under the real Content-Security-Policy without a CSP violation, console error, failed request or sideways overflow, every step-through is stepped to its end by keyboard, and under reduced motion no packet is drawn (`uv run --with playwright python scripts/browser-check.py --base … --password …`; `--shots DIR` saves the screenshots).
- [ ] Verified in Chrome with a screenshot attached to the pull request.
- [ ] Anything a page keeps after the retention purge holds no mail content or Sender data: language-model cost rows (`llm_usage`) are kept with their Conversation and Inbound Mail links set to null, so totals stay right while the mail is gone.
