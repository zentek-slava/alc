# UI guidelines

The single source for how ALC looks and behaves. Every UI change follows this document; if a change needs something that is not here, extend this document in the same pull request.

The look is **liquid glass**: translucent, softly lit panels floating over a calm green-to-blue backdrop. The feel is **quiet and obvious**: one primary action per screen, plain language, nothing to learn.

## Principles

1. **One thing per screen.** Each page answers one question (What came in? What is this draft? What would have been sent?). One primary button at most.
2. **Glass is for surfaces, not for content.** Panels are translucent; text, tables and form fields sit on them at full legibility. Never put body text directly on the backdrop.
3. **Status is always visible and never colour-only.** Every status has a dot, a word, and a colour.
4. **Use glossary terms exactly.** Labels come from `GLOSSARY.md` (Inbound Mail, Order Draft, Sender, Customer, Outbound Request, Feedback Case). UI copy is English; mail content is shown in its original German.
5. **Server renders, htmx updates.** Pages are complete HTML from the server. htmx swaps fragments for live parts (status, lists, forms). No client-side state, no build step.
6. **Motion is brief and optional.** Transitions 150–250 ms, easing `cubic-bezier(.2,.8,.2,1)`. Everything is disabled under `prefers-reduced-motion`.
7. **Calm until something needs attention.** Green leads, blue supports, and neither shouts. Amber and red appear only where a state is degraded, offline or low, so a healthy screen is quiet and a problem is the first thing the eye finds.
8. **Use the width, keep the line.** Pages fill the screen. Wide screens get more columns and side-by-side panels, never longer lines: running text stops at `--measure`.

## Tokens

All values live in `src/alc/web/static/css/tokens.css` as CSS custom properties. Templates and component styles use tokens only — **no raw hex values, pixel radii or shadows outside `tokens.css`**.

### Colour (from the Zentek brand)

| Token | Value | Use |
|---|---|---|
| `--zt-green-700` | `#008239` | Primary actions, active navigation |
| `--zt-green-500` | `#3da434` | Success, "online" |
| `--zt-green-400` | `#53ab7a` | Backdrop gradient, confidence meter, mail edges |
| `--zt-green-300` | `#78bf76` | Backdrop gradient, soft highlights |
| `--zt-blue-700` | `#004e91` | Headings, links, secondary actions |
| `--zt-blue-400` | `#3d8fd1` | Backdrop gradient, info, focus ring |
| `--zt-amber-500` | `#eea85c` | Warning, "degraded", awaiting a reply |
| `--zt-red-500` | `#d64545` | Error, "offline", destructive |
| `--zt-ink-900` | `#272626` | Body text |
| `--zt-ink-600` | `#5b6470` | Secondary text |
| `--zt-white` | `#ffffff` | Glass tint, text on dark |
| `--zt-mist` | `#fafafa` | Fallback page background |

Green leads, blue supports, white carries. Amber and red appear only as status.

Derived shades for text on tints, all at least 4.5:1 on white: `--zt-green-800` `#006a2f` (active navigation, green chips, mail labels), `--zt-red-700` `#a83232` (errors, "Offline"), `--zt-amber-800` `#8a4b08` ("Degraded", low confidence), `--zt-blue-50` `#e8f1fa` (avatar and icon discs).

Tints are the brand colours at low opacity, for chip fills and row states: `--tint-green` 14 %, `--tint-blue` 10 %, `--tint-amber` 24 %, `--tint-red` 13 %, `--tint-neutral` 11 %, `--tint-hover` (blue-700 at 4.5 %, hover on rows and quiet controls), `--tint-active` (green-700 at 10 %, the current navigation item). Lines: `--line-soft` (blue-700 at 10 %, row separators), `--line-strong` (20 %, table header rule, input and button rims), `--line-arrow` (45 %).

### Glass

| Token | Value |
|---|---|
| `--glass-bg` | `rgba(255,255,255,.56)` |
| `--glass-bg-strong` | `rgba(255,255,255,.8)` (tables, forms, long text) |
| `--glass-bg-solid` | `#fbfcfd` (reduced transparency, more contrast) |
| `--glass-border` | `1px solid rgba(255,255,255,.9)` |
| `--glass-blur` | `blur(24px) saturate(165%)` |
| `--glass-shadow` | `0 0 0 1px rgba(0,78,145,.06), 0 1px 2px rgba(0,78,145,.06), 0 10px 32px -6px rgba(0,78,145,.13), inset 0 1px 0 rgba(255,255,255,.95)` |
| `--glass-sheen` | `linear-gradient(135deg, rgba(255,255,255,.6) 0%, rgba(255,255,255,.08) 38%, rgba(255,255,255,0) 60%)` |
| `--glass-rim` | `linear-gradient(140deg, rgba(255,255,255,1) 0%, rgba(255,255,255,.35) 34%, rgba(61,143,209,.16) 72%, rgba(83,171,122,.22) 100%)` |

Three things make a panel read as glossy glass rather than a grey box: the blur of what is behind it, the diagonal sheen, and the rim — a one-pixel gradient ring (`.glass::before`) that is white where light would catch the top-left edge and fades to a hint of blue and green at the bottom right. On the calm backdrop a white rim alone disappears, so the shadow starts with a faint blue hairline and a short contact shadow before the soft drop shadow. Where `backdrop-filter` is unsupported, panels fall back to `--glass-bg-strong`; when the person asks for less transparency or more contrast (`prefers-reduced-transparency`, `prefers-contrast: more`), panels are solid `--glass-bg-solid`.

### Elevation

Three levels, all lit by the same blue-tinted light. Nothing defines its own shadow.

| Token | Value | Use |
|---|---|---|
| `--elev-1` | `0 0 0 1px rgba(0,78,145,.07), 0 1px 2px rgba(0,78,145,.07), 0 3px 10px -2px rgba(0,78,145,.1)` | Things that sit on a panel: graph tiles, secondary buttons |
| `--elev-2` | `var(--glass-shadow)` | Panels, the navigation rail |
| `--elev-3` | `0 0 0 1px rgba(0,78,145,.08), 0 4px 10px -2px rgba(0,78,145,.1), 0 18px 44px -8px rgba(0,78,145,.24)` | Things that float above the page: popovers, toasts, a hovered tile |
| `--elev-inset` | `inset 0 1px 2px rgba(0,78,145,.07)` | Recessed things: inputs, the mail sheet, the graph canvas |

Surfaces that sit on glass: `--surface-sheet` `rgba(255,255,255,.92)` (inputs, the mail text), `--surface-sticky` `rgba(250,252,253,.96)` with `--surface-sticky-blur` `blur(10px)` (a sticky table header), `--surface-well` `rgba(0,78,145,.035)` (the graph canvas).

### Backdrop

One fixed full-viewport backdrop for the whole app, and it is **calm**: a cool near-white base with two very large, heavily blurred, low-opacity colour fields (green-300 top-left, blue-400 bottom-right). It does not move. The colour is a hint that gives the glass something to refract, never a saturated wash; if the backdrop is the first thing you notice, it is too strong. Pages never define their own background.

| Token | Value | Use |
|---|---|---|
| `--backdrop-base-from` | `#f4f7f9` | Base gradient, top left |
| `--backdrop-base-to` | `#e8eef2` | Base gradient, bottom right |
| `--backdrop-base` | `linear-gradient(160deg, from 0%, to 100%)` | The base itself |
| `--backdrop-field-blur` | `blur(120px)` | Both colour fields |
| `--backdrop-field-a-opacity` | `0.16` | Green-300 field, top left |
| `--backdrop-field-b-opacity` | `0.12` | Blue-400 field, bottom right |

### System graph tokens

| Token | Value | Use |
|---|---|---|
| `--graph-edge` | `rgba(61,143,209,.5)` | Read edges (blue-400 at 50 %) |
| `--graph-edge-mail` | `rgba(83,171,122,.7)` | Edges that carry mail forward (green-400 at 70 %) |
| `--graph-edge-later` | `rgba(91,100,112,.38)` | Heartbeat edges; edges that are offline or not connected yet |
| `--graph-edge-stubbed` | `rgba(238,168,92,.75)` | Stubbed edges (amber-500 at 75 %: recorded, never sent) |
| `--graph-edge-width` | `1.75px` | Edge stroke |
| `--graph-dash` | `2 6` | Dotted edges (offline, later) |
| `--graph-arrow` | `rgba(61,143,209,.9)` | Arrowheads of read edges |
| `--graph-arrow-mail` | `var(--zt-green-400)` | Arrowheads of mail edges |
| `--graph-arrow-later` | `rgba(91,100,112,.6)` | Arrowheads of heartbeat and later edges |
| `--graph-dot-mail` | `var(--zt-green-500)` | Traffic dots, mail moving forward |
| `--graph-dot-read` | `var(--zt-blue-400)` | Traffic dots, reads |
| `--graph-dot-r` | `3.5px` | Dot radius |
| `--graph-dot-glow` | `drop-shadow(0 0 3px rgba(255,255,255,.95))` | A white halo so a dot stays visible where lines cross |
| `--graph-grid` | `radial-gradient(circle, rgba(0,78,145,.13) 1px, rgba(0,78,145,0) 1.5px)` | The canvas's dot grid |
| `--graph-zone-fill` | `rgba(0,78,145,.028)` | Zone background |
| `--graph-zone-stroke` | `rgba(0,78,145,.1)` | Zone rim |
| `--graph-zone-radius` | `16px` | Zone corners |
| `--graph-node-bg` | `linear-gradient(180deg, rgba(255,255,255,.98) 0%, rgba(248,251,253,.94) 100%)` | Node tiles |
| `--graph-node-shadow` | `var(--elev-1)` | Node tiles |
| `--graph-node-shadow-hover` | `var(--elev-3)` | A hovered or focused tile |
| `--graph-label-bg` | `rgba(255,255,255,.96)` | Edge labels, the legend |
| `--graph-pop-bg` | `var(--zt-white)` | Payload popover |
| `--graph-pop-shadow` | `var(--elev-3)` | Payload popover |
| `--graph-pop-width` | `460px` | Popover maximum width |

The favicon (`static/img/favicon.svg`, a white envelope on `--zt-green-700`) is an image file and cannot read CSS tokens; it is the one place outside `tokens.css` where a brand hex value is written out.

### Shape, space, type

- Radius: `--radius-lg: 20px` (panels), `--radius-md: 12px` (buttons, inputs, rows, tiles), `--radius-sm: 8px` (edge labels, small sheets), `--radius-pill: 999px` (chips, status, avatars).
- Spacing scale: `4, 8, 12, 16, 24, 32, 48` px as `--space-1 … --space-7`. Panel padding is `--space-5`; panels are `--space-4` apart.
- Type: **Montserrat** for headings (600, tracking `--tracking-heading: -0.012em`), **Roboto** for body (400/500), both self-hosted. Sizes `12 / 13 / 15 / 17 / 19 / 26` px as `--text-2xs … --text-xl`: page title 26, panel title 19, body 15, secondary 13, and 12 only for table headers, graph labels and code. Body line-height is 1.55, headings 1.25. Numbers in tables and times use tabular figures.
- Line length: running text (the mail text, page introductions) stops at `--measure: 88ch`.
- Icons: self-drawn inline SVG from `components/icon.html`, 20 × 20 grid, 1.6 px round strokes in `currentColor`, shown at `--icon-size: 18px`. Always decorative; the control carries its own text. No icon font, no CDN.
- Layout: left navigation rail (glass, `--rail-width: 224px`), content column uses the full remaining width (no maximum). Below 860 px the rail becomes a top bar: brand and "Sign out" on the first row, the links on a second row that scrolls sideways if there are many.

## Components

Defined once as Jinja macros in `src/alc/web/templates/components/` and styled in `components.css`. Pages compose these; they do not restyle them.

| Component | Macro | Notes |
|---|---|---|
| Panel | `panel(title, actions)` | The glass surface. `strong=True` for tables and forms. |
| Page head | `<header class="glass panel page-head">` | A compact glass bar: the page title, one sentence saying what the page answers, and at most one action on the right. |
| Button | `button(label, kind, icon_name=None)` | `primary` (green gradient, glossy), `secondary` (white sheet, blue text), `quiet` (text only), `danger`. Min height 40 px. Optional leading icon. Busy (an htmx request is running, or a plain form was submitted) dims it and shows a small spinner. |
| Icon | `icon(name)` | See "Shape, space, type". |
| Status | `status(state, label)` | Dot + word. States: `online`, `degraded`, `offline`, `unknown`. Online dot pulses gently. |
| Chip | `chip(label, tone, outline=False)` | Category and Draft State. Tones: `green`, `blue`, `amber`, `red`, `neutral`. `outline=True` (dashed rim, no fill) means nothing is decided yet: an Inbound Mail without a Category shows "Unclassified" this way, so it cannot be mistaken for a neutral Category. |
| Meter | `meter(value)` | A confidence, shown quietly: a thin bar plus the percentage in secondary text. The bar is decorative, the number carries the value. Below 70 % bar and number turn amber. |
| Table | `table(columns, extra_class="", sticky=False)` | Rows are 56 px, hover tint, whole row clickable. See "Tables". |
| Field | `field(label, name, …)` | Label above, hint below, error below in red with an icon. Focus shows the ring and a soft halo. |
| Textarea field | `textarea_field(label, name, value, hint, error, rows, maxlength)` | The multi-line field (in `field.html`): same label, hint and error layout as `field`; resizable vertically only. |
| Filter row | `filter_row(options, current, href, param, label)` | A row of pill links above a list (Inbox views, Outbox targets). Plain links (`?param=value`), so a filter survives a reload and works without JavaScript; the current one has `aria-current="true"` and the green tint. A list that is live-refreshed keeps its filter in the `hx-get` URL. |
| Empty state | `empty(title, hint, icon_name, action_label, action_href)` | A sentence saying what will appear here and why it is empty, and optionally one link to where the person can find out more. |
| Toast | `toast(message, tone)` | Top-right, auto-dismiss 4 s, for the result of an action. |
| Timeline | `timeline(items)` | Conversation page: the Conversation's mails in time order. Inbound Mail on the left (white card; a synthetic one from the dev tool carries an amber "Simulated" chip), Agent Reply on the right (blue-50 card) with its intended and actual recipient and its delivery state chip (Sent green, Refused amber, Failed red). Bodies are shown as escaped plain text, including the test-mode banner. Cards take 78 % of the width (`--timeline-width`), the full width below 860 px. |
| Payload | `payload(text, mode=None)` | Monospace block, always escaped. `mode` `"Stubbed"` or `"Real"` adds the chip (Outbound Requests); `None` for a message shape (field names and types only). In a list (Conversation page, Outbox) it sits on a white inset with its own horizontal scroll, so a wide payload never widens the page. |
| System graph | `graph_node(p)`, `graph_edge(e)`, `graph_edge_path(e)` | Architecture page only. `p` is a placed node, `e` a placed edge (`src/alc/web/graph_layout.py`). See below. |

### Tables

A table is for scanning, so it must hold still and line up.

- **Fixed columns.** `extra_class="table--fixed"` gives each column a set width through a `col-…` class on its header; one column takes what is left. A refresh then never shifts the layout.
- **Truncate, never wrap.** A long value ends in an ellipsis (`table__ellipsis`). The full value is the native tooltip on hover and appears below the row while the row has keyboard focus.
- **Two lines at most per cell.** The main value, and under it one secondary line (`cell-sub`) in 13 px secondary text: the Sender's address under the name, the exact time under the relative one.
- **Time is relative and exact.** "4 min ago" first, `02.12.2026 13:51` beneath it, both from the server (Europe/Berlin).
- **Row states.** Hover and keyboard focus tint the row and turn its link blue; pressing darkens it; focus draws the ring around the whole row.
- **Sticky header.** `sticky=True` keeps the header row in view while the page scrolls.
- **Narrow screens.** In a `table--stack` table, columns marked `hide-narrow` drop out below 1180 px and their value moves under the main one (`show-narrow`); in any other table they drop out below 860 px. Below 600 px a `table--stack` table turns each row into a two-line card.
- **Live lists keep their place.** A row link has an `id`, so htmx restores keyboard focus after the 10-second refresh.

### System graph

The Architecture page is a node-and-edge graph, not a grid of cards. It should read as a designed system diagram: a recessed canvas with a faint dot grid, tiles on it, and lines that are easy to follow.

- **Nodes** (`graph_node(p)`) are compact tiles (name, a small icon for the kind of component, status, a detail line, and optional note lines) placed on a left-to-right flow: Mailbox → Poller → Queue → Workers → Database, with the UI and external systems attached to the nodes they talk to. A short bar inside the left rim carries the state colour; a degraded or offline tile also gets a rim in that colour, so a problem stands out and a healthy graph stays calm. Every running replica of a service is its own node (Worker 1, Worker 2, …), capped at the desired replica count when Kubernetes reports it (the newest healthy heartbeats win), so a pod that was just replaced does not show as an extra tile. A service at zero replicas shows one dashed node labelled "Scaled to zero".
- **Zones** group tiles that belong together, as a quiet captioned region behind them: "Connected in a later step" around the external systems that are not connected yet, "Interface and background jobs" around the Web replicas, the Kubernetes API and the Scheduler.
- **Details are short and human.** A detail line is a headline ("Last call failed"); the reason goes on its own note line as a short phrase ("Rate limit reached", "Not authorised (HTTP 401)"), never a raw error class name. Notes also carry counts that need attention, such as "2 mails could not be categorised" on OpenAI. Text wraps at word boundaries inside the narrow tile; a word is broken only when it cannot fit on a line at all.
- **Edges** (`graph_edge_path(e)` draws the line and dots, `graph_edge(e)` the label) are thin SVG lines that end in an arrowhead at the rim of their target: green where mail moves forward, blue for reads, grey for heartbeats. **Every** edge has its own label naming what travels along it, including each copy of an edge repeated per replica (Queue → Worker 1, Queue → Worker 2, …), and each label is a focusable button whose `payload` popover shows the shape of that message (field names and types only, never real values). Labels never sit on top of each other or of a tile.
- **Rails keep repeated edges tidy.** An edge that repeats per replica leaves (or reaches) its replica on a short stub that carries that copy's label, then joins a vertical rail shared with the other copies: one rail from the queue to the Workers, one from the Workers up to the language model, one from the Workers to the database, one from the Web replicas and the Scheduler to the database. So a replica's labels always sit beside that replica, at any replica count.
- **Traffic** is shown by small dots travelling along an edge in its direction: green for mail moving forward, blue for reads. Dots run only on edges whose both ends are online, at a gentle pace (about 3 s per edge, one or two dots), and faster only while the queue has mail waiting. Edges to components that are offline or not connected yet are dotted and still.
- **Stubbed** edges (an Outbound Request that is recorded, never sent, e.g. Worker → MyNature) are dashed in amber (`--graph-edge-stubbed`), still, and labelled "recorded only". The target node itself is a normal tile with its live status ("N requests recorded, none sent"). Only components not connected yet (Salesforce) are dashed tiles with a grey dotted "later" edge.
- **The legend** sits in the canvas's bottom-left corner, which the layout always leaves free.
- **It scales.** Positions are in graph units, so the diagram keeps its proportions at every width; tile text grows a little with the canvas (12–15 px, names 13–17 px) so wide screens do not look sparse. The canvas is never narrower than 1036 px: on a narrower panel it scrolls sideways inside its well rather than squeezing labels onto tiles.
- Under `prefers-reduced-motion` there are no dots; direction is shown by arrowheads only.
- Below 860 px the graph becomes a vertical flow in the same order, followed by the list of connections.

### Fixed tone mapping

| Category | Tone | | Draft State | Tone |
|---|---|---|---|---|
| New Order Request | green | | Resolving Customer, Collecting Details | blue |
| Order Change/Cancellation | blue | | Awaiting Confirmation | amber |
| Reklamation | amber | | Confirmed | green |
| General Inquiry | neutral | | Declined | neutral |
| Not Relevant | neutral | | Stalled, Handed to Human | red |

An Inbound Mail without a Category shows the outlined neutral chip "Unclassified".

## Pages

- **Sign in.** The brand mark above one centred glass panel; under it one line saying who the tool is for and that sign-ins are recorded. Nothing else.
- **Inbox** (What came in?). A filter row (All, Needs a person — Handed to Human or Stalled —, Waiting for Sender, Confirmed), a summary line (how many Inbound Mails, how many Unclassified, how many need a person) and one table: Received, Sender, Subject, Category, Draft State, Confidence. A row opens its Conversation when it has one, otherwise the Inbound Mail.
- **Inbound Mail.** The mail text on a white sheet on the left, capped at `--measure`; Classification and Details as side panels on the right that stay in view while the text scrolls. Below 1180 px the panels stack above the text. "Back to Inbox" is the page head's one action.
- **Conversation** (What is this Order Draft?): the Order Draft's fields and Draft State next to its Outbound Requests, then the timeline. With developer tools switched on (`DEV_TOOLS_ENABLED`, off by default) a "Simulate Sender reply" form at the bottom adds a synthetic Inbound Mail; it is marked Simulated everywhere.
- **Outbox** (What would have been sent?): Outbound Requests newest first with a target filter, each marked "would have been sent" with its Stubbed payload; a second panel lists Agent Replies with their state.
- **Architecture.** A status summary line, the system graph, and "What each component does" as a multi-column list.
- **Errors.** One centred panel: an icon, what happened, what to do next, one button.

## Behaviour

- **Feedback within 100 ms.** Buttons show a busy state while an htmx request runs (`htmx-request` class, styled in `components.css`); never a blocking spinner over the page. htmx is configured with `includeIndicatorStyles: false` (the `htmx-config` meta tag in `base.html`) because it would otherwise inject a `<style>` element, which the Content Security Policy blocks. A plain form marked `data-busy-on-submit` shows the same busy state on its submit button until the next page arrives.
- **Live parts** refresh with `hx-trigger="every Ns"`: status 5 s, lists 10 s. A refresh must not move anything that did not change. A fragment that fails to refresh keeps its last content and shows an `unknown` status.
- **Destructive or outward actions** (approve a Knowledge Proposal, skip time, anything that triggers a Real Outbound Request) ask for confirmation in an inline glass dialog that states exactly what will happen.
- **Mail content is untrusted.** It is always rendered escaped as text, never as HTML, and never re-flowed in a way that changes it (no automatic hyphenation).
- **Errors** say what happened and what to do next, in one sentence. No stack traces, no codes alone. Example: after five failed sign-ins in 15 minutes the login form answers "Too many failed sign-ins. Wait 15 minutes, then try again."

## Accessibility

- Text contrast at least 4.5:1 against the *lightest* state of the glass behind it; use `--glass-bg-strong` wherever that is in doubt. Coloured text uses the dark shades (`--zt-green-800`, `--zt-red-700`, `--zt-amber-800`, `--zt-blue-700`), never the 400/500 brand colours.
- Visible focus ring on every interactive element: `2px solid var(--zt-blue-400)`, offset 2 px. Inputs add `--focus-halo`.
- Full keyboard operation; a "Skip to content" link is the first stop on every signed-in page; the navigation rail is a `<nav>` landmark and the page has one `<main>`; live regions use `aria-live="polite"`. A region that scrolls sideways (the graph on a narrow panel) is focusable so it can be scrolled by keyboard.
- Targets at least 40 × 40 px.
- Glass honours `prefers-reduced-transparency` and `prefers-contrast: more` (solid panels), and motion honours `prefers-reduced-motion`.

## Checklist for every UI change

- [ ] Uses existing component macros; any new component is added to this document.
- [ ] No raw colours, radii or shadows outside `tokens.css`.
- [ ] Labels use glossary terms.
- [ ] Empty, loading and error states exist.
- [ ] Works by keyboard, with reduced motion, and at 860 px width.
- [ ] Wide screens (1920 px) are neither stretched nor empty; no line of running text is longer than `--measure`.
- [ ] Verified in Chrome with a screenshot attached to the pull request.
