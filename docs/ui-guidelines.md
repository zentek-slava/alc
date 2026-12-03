# UI guidelines

The single source for how ALC looks and behaves. Every UI change follows this document; if a change needs something that is not here, extend this document in the same pull request.

The look is **liquid glass**: translucent, softly lit panels floating over a calm green-to-blue backdrop. The feel is **quiet and obvious**: one primary action per screen, plain language, nothing to learn.

## Principles

1. **One thing per screen.** Each page answers one question (What came in? What is this draft? What would have been sent? How did the agent handle it?). One primary button at most.
2. **Glass is for surfaces, not for content.** Panels are translucent; text, tables and form fields sit on them at full legibility. Never put body text directly on the backdrop.
3. **Status is always visible and never colour-only.** Every status has a dot, a word, and a colour.
4. **Use glossary terms exactly.** Labels come from `GLOSSARY.md` (Inbound Mail, Order Draft, Sender, Customer, Outbound Request, Feedback Case). UI copy is English; mail content is shown in its original German.
5. **Server renders, htmx updates.** Pages are complete HTML from the server. htmx swaps fragments for live parts (status, lists, forms). No client-side state, no build step.
6. **Motion is brief and optional.** Transitions 150–250 ms, easing `cubic-bezier(.2,.8,.2,1)`. Everything is disabled under `prefers-reduced-motion`.
7. **Calm until something needs attention.** Green leads, blue supports, and neither shouts. Amber and red appear only where a state is degraded, offline or low, so a healthy screen is quiet and a problem is the first thing the eye finds.
8. **Use the width, keep the line.** Pages fill the screen. Wide screens get more columns and side-by-side panels, never longer lines: running text stops at `--measure`.

## Tokens

All values live in `src/alc/web/static/css/tokens.css` as CSS custom properties. Templates and component styles use tokens only — **no raw hex values, pixel radii or shadows outside `tokens.css`**. The tables below list every token with its exact value, in the file's order; `tests/test_ui_guidelines.py` fails when they drift apart.

Green leads, blue supports, white carries. Amber and red appear only as status. Coloured text uses the dark shades (`--zt-green-800`, `--zt-red-700`, `--zt-amber-800`, `--zt-blue-700`), all at least 4.5:1 on white.

**Glass.** Three things make a panel read as glossy glass rather than a grey box: the blur of what is behind it, the diagonal sheen, and the rim — a one-pixel gradient ring (`.glass::before`) that is white where light would catch the top-left edge and fades to a hint of blue and green at the bottom right. On the calm backdrop a white rim alone disappears, so the shadow starts with a faint blue hairline and a short contact shadow before the soft drop shadow. Where `backdrop-filter` is unsupported, panels fall back to `--glass-bg-strong`; when the person asks for less transparency or more contrast (`prefers-reduced-transparency`, `prefers-contrast: more`), panels are solid `--glass-bg-solid`.

**Elevation.** Three levels, all lit by the same blue-tinted light. Nothing defines its own shadow.

**Backdrop.** One fixed full-viewport backdrop for the whole app, and it is **calm**: a cool near-white base with two very large, heavily blurred, low-opacity colour fields (green-300 top-left, blue-400 bottom-right). It does not move. If the backdrop is the first thing you notice, it is too strong. Pages never define their own background.

#### Colour (Zentek brand)

| Token | Value | Use |
|---|---|---|
| `--zt-green-700` | `#008239` | Primary actions, active navigation |
| `--zt-green-500` | `#3da434` | Success, "online" |
| `--zt-green-400` | `#53ab7a` | Confidence meter, mail edges |
| `--zt-green-300` | `#78bf76` | Backdrop field, soft highlights |
| `--zt-blue-700` | `#004e91` | Headings, links, secondary actions, the Agent page's taken path |
| `--zt-blue-400` | `#3d8fd1` | Info, focus ring, read edges |
| `--zt-amber-500` | `#eea85c` | Warning, "degraded", waiting for the Sender |
| `--zt-red-500` | `#d64545` | Error, "offline", hand-over to a person |
| `--zt-ink-900` | `#272626` | Body text |
| `--zt-ink-600` | `#5b6470` | Secondary text |
| `--zt-white` | `#ffffff` | Glass tint, text on dark |
| `--zt-mist` | `#fafafa` | Fallback page background |

#### Derived colours (tints and shades of the brand colours)

| Token | Value | Use |
|---|---|---|
| `--zt-blue-50` | `#e8f1fa` | Avatar and icon discs, Agent Reply cards |
| `--zt-green-800` | `#006a2f` | Text on green: active navigation, green chips, mail labels |
| `--zt-red-700` | `#a83232` | Text on red: errors, "Offline", hand-over reason |
| `--zt-amber-800` | `#8a4b08` | Text on amber: "Degraded", low confidence, waiting counts |
| `--tint-green` | `rgba(61, 164, 52, 0.14)` | Green chip fill |
| `--tint-blue` | `rgba(0, 78, 145, 0.1)` | Blue chip fill, step markers |
| `--tint-amber` | `rgba(238, 168, 92, 0.24)` | Amber chip fill, wait markers |
| `--tint-red` | `rgba(214, 69, 69, 0.13)` | Red chip fill |
| `--tint-neutral` | `rgba(91, 100, 112, 0.11)` | Neutral chip fill |
| `--tint-hover` | `rgba(0, 78, 145, 0.045)` | Hover on rows and quiet controls |
| `--tint-active` | `rgba(0, 130, 57, 0.1)` | Current navigation item, selected row |
| `--line-soft` | `rgba(0, 78, 145, 0.1)` | Row separators, card rims |
| `--line-strong` | `rgba(0, 78, 145, 0.2)` | Table header rule, input and button rims |
| `--line-arrow` | `rgba(0, 78, 145, 0.45)` | Dashed placeholder rims |
| `--overlay-toast` | `rgba(255, 255, 255, 0.94)` | Toast background |

#### Glass

| Token | Value | Use |
|---|---|---|
| `--glass-bg` | `rgba(255, 255, 255, 0.56)` | Panels |
| `--glass-bg-strong` | `rgba(255, 255, 255, 0.8)` | Panels with tables, forms, long text |
| `--glass-bg-solid` | `#fbfcfd` | Panels under reduced transparency or more contrast |
| `--glass-border` | `1px solid rgba(255, 255, 255, 0.9)` | Panel rim fallback |
| `--glass-blur` | `blur(24px) saturate(165%)` | What is behind a panel |
| `--glass-shadow` | `0 0 0 1px rgba(0, 78, 145, 0.06), 0 1px 2px rgba(0, 78, 145, 0.06), 0 10px 32px -6px rgba(0, 78, 145, 0.13), inset 0 1px 0 rgba(255, 255, 255, 0.95)` | Panel shadow (= `--elev-2`) |
| `--glass-sheen` | `linear-gradient(135deg, rgba(255, 255, 255, 0.6) 0%, rgba(255, 255, 255, 0.08) 38%, rgba(255, 255, 255, 0) 60%)` | The diagonal sheen |
| `--glass-rim` | `linear-gradient(140deg, rgba(255, 255, 255, 1) 0%, rgba(255, 255, 255, 0.35) 34%, rgba(61, 143, 209, 0.16) 72%, rgba(83, 171, 122, 0.22) 100%)` | The one-pixel gradient rim |

#### Elevation

| Token | Value | Use |
|---|---|---|
| `--elev-1` | `0 0 0 1px rgba(0, 78, 145, 0.07), 0 1px 2px rgba(0, 78, 145, 0.07), 0 3px 10px -2px rgba(0, 78, 145, 0.1)` | Things that sit on a panel: graph tiles, cards, secondary buttons |
| `--elev-2` | `var(--glass-shadow)` | Panels, the navigation rail |
| `--elev-3` | `0 0 0 1px rgba(0, 78, 145, 0.08), 0 4px 10px -2px rgba(0, 78, 145, 0.1), 0 18px 44px -8px rgba(0, 78, 145, 0.24)` | Things that float: popovers, toasts, a hovered tile |
| `--elev-inset` | `inset 0 1px 2px rgba(0, 78, 145, 0.07)` | Recessed things: inputs, the mail sheet, the graph canvas |

#### Surfaces that sit on glass

| Token | Value | Use |
|---|---|---|
| `--surface-sheet` | `rgba(255, 255, 255, 0.92)` | Inputs, the mail text, payloads, cards |
| `--surface-sticky` | `rgba(250, 252, 253, 0.96)` | A sticky table header |
| `--surface-sticky-blur` | `blur(10px)` | A sticky table header |
| `--surface-well` | `rgba(0, 78, 145, 0.035)` | The graph canvas, meters |

#### Buttons

| Token | Value | Use |
|---|---|---|
| `--button-primary-bg` | `linear-gradient(180deg, var(--zt-green-500) 0%, var(--zt-green-700) 100%)` | Primary button |
| `--button-primary-bg-hover` | `linear-gradient(180deg, var(--zt-green-700) 0%, var(--zt-green-800) 100%)` | Primary button, hover |
| `--button-primary-shadow` | `0 1px 2px rgba(0, 106, 47, 0.3), 0 6px 16px -4px rgba(0, 130, 57, 0.4), inset 0 1px 0 rgba(255, 255, 255, 0.4)` | Primary button |
| `--button-danger-bg` | `linear-gradient(180deg, var(--zt-red-500) 0%, var(--zt-red-700) 100%)` | Danger button |
| `--brand-mark-bg` | `linear-gradient(150deg, var(--zt-green-500) 0%, var(--zt-green-700) 55%, var(--zt-blue-700) 140%)` | The brand mark |
| `--brand-mark-shadow` | `0 1px 2px rgba(0, 106, 47, 0.3), 0 6px 14px -4px rgba(0, 130, 57, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.45)` | The brand mark |

#### Backdrop

| Token | Value | Use |
|---|---|---|
| `--backdrop-base-from` | `#f4f7f9` | Base gradient, top left |
| `--backdrop-base-to` | `#e8eef2` | Base gradient, bottom right |
| `--backdrop-base` | `linear-gradient(160deg, var(--backdrop-base-from) 0%, var(--backdrop-base-to) 100%)` | The base itself |
| `--backdrop-field-blur` | `blur(120px)` | Both colour fields |
| `--backdrop-field-a-opacity` | `0.16` | Green-300 field, top left |
| `--backdrop-field-b-opacity` | `0.12` | Blue-400 field, bottom right |

#### System graph

| Token | Value | Use |
|---|---|---|
| `--graph-edge` | `rgba(61, 143, 209, 0.5)` | Read edges; next-step edges on the Agent page |
| `--graph-edge-mail` | `rgba(83, 171, 122, 0.7)` | Edges that carry mail forward; end-state edges on the Agent page |
| `--graph-edge-later` | `rgba(91, 100, 112, 0.38)` | Heartbeat edges; offline, not connected yet or not built yet |
| `--graph-edge-stubbed` | `rgba(238, 168, 92, 0.75)` | Stubbed edges (recorded, never sent) |
| `--graph-arrow` | `rgba(61, 143, 209, 0.9)` | Arrowheads of read and next-step edges |
| `--graph-arrow-mail` | `var(--zt-green-400)` | Arrowheads of mail and end-state edges |
| `--graph-arrow-later` | `rgba(91, 100, 112, 0.6)` | Arrowheads of heartbeat and later edges |
| `--graph-dot-mail` | `var(--zt-green-500)` | Traffic dots, mail moving forward |
| `--graph-dot-read` | `var(--zt-blue-400)` | Traffic dots, reads; Agent page step dots |
| `--graph-dot-r` | `3.5px` | Dot radius |
| `--graph-dot-glow` | `drop-shadow(0 0 3px rgba(255, 255, 255, 0.95))` | A white halo so a dot stays visible where lines cross |
| `--graph-edge-width` | `1.75px` | Edge stroke |
| `--graph-dash` | `2 6` | Dotted edges |
| `--graph-zone-fill` | `rgba(0, 78, 145, 0.028)` | Zone background |
| `--graph-zone-stroke` | `rgba(0, 78, 145, 0.1)` | Zone rim |
| `--graph-zone-radius` | `16px` | Zone corners |
| `--graph-grid` | `radial-gradient(circle, rgba(0, 78, 145, 0.13) 1px, rgba(0, 78, 145, 0) 1.5px)` | The canvas's dot grid |
| `--graph-node-bg` | `linear-gradient(180deg, rgba(255, 255, 255, 0.98) 0%, rgba(248, 251, 253, 0.94) 100%)` | Tiles |
| `--graph-node-shadow` | `var(--elev-1)` | Tiles |
| `--graph-node-shadow-hover` | `var(--elev-3)` | A hovered or focused tile |
| `--graph-label-bg` | `rgba(255, 255, 255, 0.96)` | Edge labels, the legend |
| `--graph-pop-shadow` | `var(--elev-3)` | Payload popover |
| `--graph-pop-width` | `460px` | Popover maximum width |
| `--graph-pop-bg` | `var(--zt-white)` | Payload popover |

#### Agent page (the Order Draft loop)

| Token | Value | Use |
|---|---|---|
| `--agent-edge-wait` | `rgba(238, 168, 92, 0.85)` | Transitions into the waiting step |
| `--agent-edge-handover` | `rgba(214, 69, 69, 0.7)` | Transitions that hand over to a person |
| `--agent-path` | `var(--zt-blue-700)` | The path one Conversation took, its current step |
| `--agent-path-halo` | `rgba(0, 78, 145, 0.18)` | Ring around the current step |
| `--agent-wait-bg` | `linear-gradient(180deg, rgba(255, 252, 246, 0.98) 0%, rgba(253, 246, 234, 0.94) 100%)` | The waiting step's tile |

#### Shape

| Token | Value | Use |
|---|---|---|
| `--radius-lg` | `20px` | Panels |
| `--radius-md` | `12px` | Buttons, inputs, rows, tiles, cards |
| `--radius-sm` | `8px` | Edge labels, small sheets |
| `--radius-pill` | `999px` | Chips, status, avatars, filter links |

#### Spacing

| Token | Value | Use |
|---|---|---|
| `--space-1` | `4px` |  |
| `--space-2` | `8px` |  |
| `--space-3` | `12px` |  |
| `--space-4` | `16px` | Gap between panels |
| `--space-5` | `24px` | Panel padding |
| `--space-6` | `32px` |  |
| `--space-7` | `48px` |  |

#### Type

| Token | Value | Use |
|---|---|---|
| `--font-heading` | `"Montserrat", "Segoe UI", "Helvetica Neue", Arial, sans-serif` | Headings (600) |
| `--font-body` | `"Roboto", "Segoe UI", "Helvetica Neue", Arial, sans-serif` | Body (400/500) |
| `--font-mono` | `ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace` | Payloads |
| `--text-2xs` | `12px` | Table headers, graph labels, code |
| `--text-xs` | `13px` | Secondary text |
| `--text-sm` | `15px` | Body |
| `--text-md` | `17px` | Tile names on wide screens |
| `--text-lg` | `19px` | Panel titles |
| `--text-xl` | `26px` | Page titles |
| `--line-height` | `1.55` | Body |
| `--line-height-tight` | `1.25` | Headings |
| `--tracking-heading` | `-0.012em` | Headings |
| `--measure` | `88ch` | Longest line of running text |

#### Conversation timeline

| Token | Value | Use |
|---|---|---|
| `--timeline-in-bg` | `var(--zt-white)` | Inbound Mail cards |
| `--timeline-out-bg` | `var(--zt-blue-50)` | Agent Reply cards |
| `--timeline-width` | `78%` | Timeline card width |

#### Layout

| Token | Value | Use |
|---|---|---|
| `--rail-width` | `224px` | Navigation rail |
| `--content-max` | `none` | Content column (no maximum) |
| `--target-min` | `40px` | Smallest click target |
| `--row-height` | `56px` | Table rows |
| `--dot-size` | `8px` | Status dot |
| `--icon-size` | `18px` | Icons |
| `--mark-size` | `36px` | Brand mark |
| `--focus-ring` | `2px solid var(--zt-blue-400)` | Focus ring |
| `--focus-offset` | `2px` | Focus ring offset |
| `--focus-halo` | `0 0 0 4px rgba(61, 143, 209, 0.22)` | Input focus halo |

#### Motion

| Token | Value | Use |
|---|---|---|
| `--pulse-rest` | `0 0 0 0 rgba(61, 164, 52, 0.35)` | Online dot pulse, rest |
| `--pulse-peak` | `0 0 0 5px rgba(61, 164, 52, 0)` | Online dot pulse, peak |
| `--ease` | `cubic-bezier(.2, .8, .2, 1)` | All transitions |
| `--duration` | `200ms` | Transitions |
| `--duration-fast` | `150ms` | Hover, popovers |
| `--toast-life` | `4s` | Toast auto-dismiss |

The favicon (`static/img/favicon.svg`, a white envelope on `--zt-green-700`) is an image file and cannot read CSS tokens; it is the one place outside `tokens.css` where a brand hex value is written out.

### Shape, space, type

- Panel padding is `--space-5`; panels are `--space-4` apart.
- Type: **Montserrat** for headings (600, tracking `--tracking-heading`), **Roboto** for body (400/500), both self-hosted. Page title 26, panel title 19, body 15, secondary 13, and 12 only for table headers, graph labels and code. Numbers in tables and times use tabular figures.
- Line length: running text (the mail text, timeline bodies, page introductions, forms) stops at `--measure`.
- Icons: self-drawn inline SVG from `components/icon.html`, 20 × 20 grid, 1.6 px round strokes in `currentColor`, shown at `--icon-size`. Always decorative; the control carries its own text. No icon font, no CDN. `knowledge` (an open book) marks Knowledge in the rail and Knowledge Entries used by a step; `coins` marks language-model cost; `plus`, `edit` and `archive` lead the matching buttons; `skip` (two forward triangles) marks Skip time; `alert` marks Stalled and things to check by hand; `feedback` (a flag) marks Feedback in the rail, "Mark as incorrect" and Feedback Cases.
- Layout: left navigation rail (glass, `--rail-width`): Inbox, Outbox, Knowledge, Feedback, Agent, Architecture. The content column uses the full remaining width (no maximum). Below 860 px the rail becomes a top bar: brand and "Sign out" on the first row, the links on a second row that scrolls sideways if there are many.

## Components

Defined once as Jinja macros in `src/alc/web/templates/components/` and styled in `components.css`. Pages compose these; they do not restyle them.

| Component | Macro | Notes |
|---|---|---|
| Panel | `panel(title, actions)` | The glass surface. `strong=True` for tables and forms. |
| Page head | `<header class="glass panel page-head">` | A compact glass bar: the page title, one sentence saying what the page answers, and its actions (`panel__actions`, with icons) on the right: at most one secondary, plus "Back". |
| Button | `button(label, kind, icon_name=None)` | `primary` (green gradient, glossy), `secondary` (white sheet, blue text), `quiet` (text only), `danger`. Min height 40 px. Optional leading icon. Busy (an htmx request is running, or a plain form was submitted) dims it and shows a small spinner. |
| Icon | `icon(name)` | See "Shape, space, type". |
| Status | `status(state, label)` | Dot + word. States: `online`, `degraded`, `offline`, `unknown`. Online dot pulses gently. |
| Chip | `chip(label, tone, outline=False)` | Category and Draft State. Tones: `green`, `blue`, `amber`, `red`, `neutral`. `outline=True` (dashed rim, no fill) means nothing is decided yet: an Inbound Mail without a Category shows "Unclassified" this way, so it cannot be mistaken for a neutral Category. |
| Meter | `meter(value)` | A confidence, shown quietly: a thin bar plus the percentage in secondary text. The bar is decorative, the number carries the value. Below 70 % bar and number turn amber. |
| Table | `table(columns, extra_class="", sticky=False)` | Rows are 56 px, hover tint, whole row clickable. See "Tables". |
| Field | `field(label, name, …)` | Label above, hint below, error below in red with an icon. Focus shows the ring and a soft halo. |
| Textarea field | `textarea_field(label, name, value, hint, error, rows, maxlength)` | The multi-line field (in `field.html`): same label, hint and error layout as `field`; resizable vertically only. |
| Filter row | `filter_row(options, current, href, param, label, extra)` | A row of pill links above a list (Inbox views, Outbox targets). `extra` keeps another filter on every link (e.g. `stage=details`), so two rows combine. Plain links (`?param=value`), so a filter survives a reload and works without JavaScript; the current one has `aria-current="true"` and the green tint. A list that is live-refreshed keeps its filter in the `hx-get` URL. |
| Empty state | `empty(title, hint, icon_name, action_label, action_href)` | A sentence saying what will appear here and why it is empty, and optionally one link to where the person can find out more. |
| Toast | `toast(message, tone)` | Top-right, auto-dismiss 4 s, for the result of an action. |
| Timeline | `timeline(items)` | Conversation page: the Conversation's mails in time order. Inbound Mail on the left (white card; a synthetic one from the dev tool carries an amber "Simulated" chip), Agent Reply on the right (blue-50 card) with its intended and actual recipient and its delivery state chip (Sending blue, Sent green, Refused amber, Unconfirmed amber — the send may or may not have happened, it is never retried —, Failed red). A reminder carries a blue "Reminder" chip, the summary sent again by the timer pass a blue "Summary sent again" chip. Events sit centred between the cards on a dashed sheet, each with an icon, a chip and one sentence: Stalled (alert icon, red chip and rim: "No answer from the Sender for too long … A person follows up"), Skip time (skip icon, amber "Simulated" chip, how many days). Bodies are shown as escaped plain text, including the test-mode banner, and stop at `--measure`. Cards take 78 % of the width (`--timeline-width`), the full width below 860 px. |
| State timeline | `state_timeline(steps, labels)` | Agent page: one Conversation's run, a vertical list of steps on a thin rail. Each step: its label, a "Started by" chip where a run begins (New Inbound Mail, Sender reply, Retry, Timer), its time to the second, how long it took or how long it waited for the Sender (an amber clock marker; "so far" and a ring while it is still waiting), the next step, and what changed as `field: old → new` (old struck through). Only structured values: Order Draft fields and resolution results. Text taken from a mail shows as "hidden (N characters)". A waiting step lists its markers (`RunEvent`) as small tinted rows with an icon and the time: the reminder or the summary sent again (mail icon; amber when it was not confirmed sent, red when it failed), Stalled (alert icon, amber), the Salesforce Case (cloud icon: "recorded (Stubbed, not sent)", "created: <Case id>" green, "failed after N attempts: check by hand" red, "handed over, not confirmed" amber) and Skip time (skip icon, amber "Simulated" chip). A wait that ended in Stalled gets the alert marker and "then Stalled". |
| Card | `<li class="stack__item card">` | A raised item in a list (Outbound Requests): a head row with an icon and title, chips, secondary meta and an optional action on the right; details below. `card--amber` / `card--red` add a 3 px rim on the left for an item someone must check by hand. |
| Outbound card | `outbound_card(o, open=False, conversation=False)` (in `outbound.html`) | One Outbound Request on the Outbox and the Conversation page: target, a Stubbed (neutral) or Real (amber) chip and, for a Real Salesforce Case, its state chip with one sentence: Sending (blue, "being created in Salesforce now"), Sent (green, "Case <id>"), Retrying (amber, "attempt N of 6 failed (reason); tried again from <time>"), Failed (red, "failed after N attempts (reason): create the Case by hand"), Unconfirmed (amber, "cut off while being created: check in Salesforce whether the Case exists; it is not created again"). Failed for good and Unconfirmed get the card's amber or red rim. The payload sits behind a disclosure; `conversation=True` links the Conversation. |
| Disclosure | `<details class="disclosure">` | Long secondary content (a payload) behind a "Payload" summary; the first item in a list may start open. |
| Callout | `<div class="glass panel callout callout--amber">` | A one-paragraph message above a page's panels, with an icon (e.g. "This Conversation is no longer available"). |
| Payload | `payload(text, mode=None)` | Monospace block, always escaped. `mode` `"Stubbed"` or `"Real"` adds the chip; in a card the chip sits in the card's head instead. In a card, long lines wrap (a Salesforce Case's Description is one long line), so a card never widens the page. `None` for a message shape (field names and types only). In a list it sits on a white inset with its own horizontal scroll, so a wide payload never widens the page. |
| System graph | `graph_node(p)`, `graph_edge(e)`, `graph_edge_path(e)` | Architecture page. `p` is a placed node, `e` a placed edge (`src/alc/web/graph_layout.py`). See below. |
| Agent graph | `_agent_nodes.html`, `_agent_edges.html`, `_agent_moves.html` | Agent page. The same canvas, tiles, labels and legend as the system graph, placed by `src/alc/web/agent_layout.py`. See "Agent graph". |
| Select field | `select_field(label, name, options, value, hint, error)` | A native `<select>` (in `field.html`) with the same label, hint and error layout as `field`. `options` is a list of (value, label). |
| Character count | `char_count(for_id, current, maximum)` | Under a textarea with a limit: "n / max characters", rendered by the server and updated while typing (`static/js/app.js`, `aria-live="polite"`); turns red above the limit. |
| Confirmation dialog | `confirm_dialog(label, action, csrf_token, message, confirm_label, kind, id=None, open=False, fields={}, trigger_kind=None, icon_name=None)` | The one confirmation dialog, for destructive or outward actions, for settings that change how the system behaves (the daily language-model limit) and for developer tools (Skip time, Send a burst of test mail, Remove burst mail). A `<details>` element: its summary is the trigger button (styled `trigger_kind`, default `kind`, with an optional icon); opened, an opaque strong glass card states exactly what will happen and holds the form with the confirming button (`kind`) and Cancel. Hidden form fields come from `fields`; extra visible fields (e.g. an optional reason, the new limit) from `{% call %}`. `open=True` renders it open, used when the server rejected the input so the error shows next to the field. Works without JavaScript; Cancel and Escape close it. |
| Budget meter | `budget_meter(spent, limit, share, reached, warning)` (in `cost.html`) | Today's language-model spend against the daily limit: a full-width 8 px bar on the recessed well (green; amber from 80 %; red once reached) and "≈ $x of $y today (n %)", the amount in the heading face. The bar is decorative, the words carry the value. A native `<progress>`, so no inline style. |
| Bar list | `bar_list(days, label)` (in `cost.html`) | A small bar chart made of rows: the day, a bar relative to the highest day (blue-400; today green-400), the amount right-aligned in tabular figures, "–" for a day without calls. Oldest first. Native `<progress>` bars (strict CSP: no inline widths). |
| Stat | `stat(label, value, sub=None)` (in `cost.html`) | One figure on a raised sheet (`--elev-1`) inside a `<dl>`: a 12 px label, the value in the heading face, a secondary line (tokens, a date). Used in a grid of 2–4. |
| Diff | `diff_side(side, empty_label)` | One side of a word diff (`alc.domain.knowledge.word_diff`) inside a `.diff` grid of rows (label, Current, Proposed). Removed words: red tint and struck through on the Current side; added words: green tint and underlined on the Proposed side; each also carries a visually hidden "[removed: …]" / "[added: …]" marker, so the change is never colour-only. Below 860 px each row stacks, with Current and Proposed labels. Text is escaped. |
| Scaling strip | `_scaling_strip.html` | Architecture page, under the summary: "Worker scaling". A status phrase (Scaling up: 3 of 4 replicas ready, At the floor of 2, Scaled to zero, …), five numbers as `stat`s in a `<dl>` (Running, Wanted, Floor, Ceiling, Waiting; "–" when unknown) and two sparklines for the last 10 minutes (Waiting in the queue in `--zt-blue-400`, Running Workers in `--zt-green-500`, each with its peak). Sparklines are SVG polylines in a 240 × 48 box on `--surface-well`; no chart library, no inline style. Refreshed out of band with the diagram. |
| Choice list | `choices(legend, name, options, value, error, hint)` | Radio options in a `<fieldset>` with a legend (`choices.html`): each option is a whole-row target of at least 40 px with an optional hint line; the checked one has the green tint. For a short list of mutually exclusive answers (what was wrong, which candidate was right). Error below in red with an icon, like `field`. |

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
- **Zones** group tiles that belong together, as a quiet captioned region behind them: "External systems" across the top (Snowflake, Zentek Connect, MyNature, SendGrid and Salesforce, all live tiles; its head is tall enough for the caption and the Scheduler's two lanes), "Interface and background jobs" around the Web replicas, the Kubernetes API and the Scheduler.
- **Details are short and human.** A detail line is a headline ("Last call failed"); the reason goes on its own note line as a short phrase ("Rate limit reached", "Not authorised (HTTP 401)"), never a raw error class name. Notes also carry counts that need attention, such as "2 mails could not be categorised" on OpenAI. Text wraps at word boundaries inside the narrow tile; a word is broken only when it cannot fit on a line at all.
- **Edges** (`graph_edge_path(e)` draws the line and dots, `graph_edge(e)` the label) are thin SVG lines that end in an arrowhead at the rim of their target: green where mail moves forward, blue for reads, grey for heartbeats. **Every** edge has its own label naming what travels along it, including each copy of an edge repeated per replica (Queue → Worker 1, Queue → Worker 2, …), and each label is a focusable button whose `payload` popover shows the shape of that message (field names and types only, never real values). Labels never sit on top of each other or of a tile.
- **Rails keep repeated edges tidy.** An edge that repeats per replica leaves (or reaches) its replica on a short stub that carries that copy's label, then joins a vertical rail shared with the other copies: one rail from the queue to the Workers, one from the Workers up to the language model, one from the Workers to the database, one from the Web replicas and the Scheduler to the database. The Scheduler reaches the external systems from its left side on three stubs, 30 units apart, each with its label beside the Scheduler: the directory refresh (top) rises on the innermost left-rim rail into Snowflake's left side; the reminder (middle, green, to SendGrid) and the Salesforce Case (bottom) rise on rails further out and run along their own lanes inside the External systems zone's head, above the tiles, down into their target's top. The paths nest, so they never cross each other or a tile. So a replica's labels always sit beside that replica, at any replica count.
- **Traffic** is shown by small dots travelling along an edge in its direction: green for mail moving forward, blue for reads. Dots run only on edges whose both ends are online, at a gentle pace (about 3 s per edge, one or two dots), and faster only while the queue has mail waiting. Edges to components that are offline or not connected yet are dotted and still.
- **Stubbed** edges (an Outbound Request that is recorded, never sent, e.g. Worker → MyNature) are dashed in amber (`--graph-edge-stubbed`), still, and labelled "recorded only". The target node itself is a normal tile with its live status ("N requests recorded, none sent"). **Switched writes:** the Scheduler → Salesforce "Case on Stalled" edge is Stubbed while the Case switch is off (or its state unknown) and a solid blue write edge without dots while it is on (ADR-0004). The Salesforce tile shows the switch and the Cases recorded or created; it turns degraded with a note ("Cases to check by hand: 1 failed, 2 unconfirmed", "N Cases to be tried again") whatever the switch says now. Components not connected yet would be dashed tiles with a grey dotted "later" edge; none are left.
- **The legend** sits in the canvas's bottom-left corner, which the layout always leaves free.
- **Tiles grow, labels keep clear.** The layout estimates each tile's height from its text (name, detail, notes) and gives a whole row the height of its tallest tile (`gh-N` classes set the minimum height); external tiles grow upwards from a shared bottom line, so a tile with a long status never runs into the label of the edge below it.
- **It scales.** Positions are in graph units (1340 wide), so the diagram keeps its proportions at every width; tile text grows a little with the canvas (12–15 px, names 13–17 px) so wide screens do not look sparse. The canvas is never narrower than 1060 px: on a narrower panel it scrolls sideways inside its well rather than squeezing labels onto tiles.
- Under `prefers-reduced-motion` there are no dots; direction is shown by arrowheads only.
- Below 860 px the graph becomes a vertical flow in the same order, followed by the list of connections.
- **Scaling is visible.** Replicas that Kubernetes wants but that have not reported yet are grey "Starting" tiles; a Worker that received SIGTERM is a grey "Stopping" tile until it exits, and one that exited cleanly disappears at once. New tiles fade in, removed tiles fade out where they stood, and tiles that stay glide to their new place (`static/js/app.js`; no motion under reduced motion). Mail edges run faster with mail waiting and faster still with a backlog of 20 or more (`RUSH`: four dots, 0.8 s per trip).

### Agent graph

The Agent page draws the agent's Order Draft loop in the system graph's language: the recessed canvas, white tiles with a coloured bar inside the left rim, thin lines with arrowheads and boxed labels. It is derived from the compiled LangGraph (`compiled.get_graph()`): every node and transition is on the page, and `tests/test_agent_page.py` fails when one is missing. Short labels and one-line descriptions live next to the graph definition (`STEPS`, `TRANSITIONS` in `src/alc/agent/graph.py`); positions and routes are drawn by hand in `agent_layout.py` (1400 units wide).

- **Tiles.** A step tile shows its label and icon, small marks for what it does (language model, reads Order history or Zentek Connect, may send an Agent Reply, may hand over to a person), and how many Conversations are there now. The waiting step is amber with a clock ("N waiting"); the end states sit on the right: Confirmed (green, check), Declined (neutral), Handed to Human (red, person icon), Stalled (red, alert icon). The waiting step also carries a mail mark "Reminds the Sender after N days" (the configured reminder days).
- **Lines.** Blue for the next step, amber into the waiting step, red where a step hands over to a person, green into an end state. **Timer transitions** are not in the compiled graph: the scheduler's timer pass makes them (`TIMER_TRANSITIONS` in `alc.agent.graph`). "Wait for the Sender → Stalled" is drawn dotted in red with a clock icon in its label, "no answer for N days" from the configured stall days, and a legend line "Timer: the scheduler, no mail needed". A dashed grey line and the legend's "Dashed: not built yet" appear only while a transition is planned but not built (none now). Labels on long runs may be wider (`alabel--wide`); labels never cover a tile or another label.
- **Live.** Counts refresh every 5 s. Each refresh also sends a fresh dot layer with one dot per transition taken since the last refresh (from the step log); each dot runs once along its line and fades out. The line layer is only re-sent when it would change, so it never flickers. No dots under reduced motion.
- **One Conversation** (`/agent?conversation=<id>`): the path it took is drawn in `--agent-path` at double width, the steps it visited keep their colour, the others fade; the current step gets a ring and a "Here now", "Waiting here" or "Ended here" badge. Its state timeline follows below the graph.
- **Below 860 px** the canvas keeps its shape and scrolls sideways inside its well (the loop's shape is the point; a list would lose it).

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
- **Inbox** (What came in?). A filter row (All, Needs a person — Handed to Human or Stalled, or still waiting on an Agent Reply that is Unconfirmed —, Waiting for Sender, Confirmed), a summary line (how many Inbound Mails, how many Unclassified, how many need a person), under "Needs a person" an amber callout when Salesforce Cases need checking by hand (failed for good or unconfirmed, with a link to the Outbox's Salesforce filter) and another when Conversations wait on an Agent Reply that is Unconfirmed, and one table: Received, Sender, Subject, Category, Draft State, Confidence. A row opens its Conversation when it has one, otherwise the Inbound Mail.
- **Inbound Mail.** The mail text on a white sheet on the left, capped at `--measure`; Classification and Details as side panels on the right that stay in view while the text scrolls. Below 1180 px the panels stack above the text. "Back to Inbox" is the page head's one action.
- **Conversation** (What is this Order Draft?): the page head links back to the Inbox and to "See how the agent handled this" (the Agent page for this Conversation). The Order Draft's fields and Draft State — for a handed-over draft also "Why a person" in plain words — sit next to its Outbound Requests (cards, payload behind a disclosure), then the timeline. With developer tools switched on (`DEV_TOOLS_ENABLED`, off by default) a "Simulate Sender reply" panel at the bottom (amber rim, "Developer tool" chip, form capped at `--measure`) adds a synthetic Inbound Mail; it is marked Simulated everywhere. Below it, in the same developer-tool style, **Skip time**: the waiting time now (clock icon) and +1 day, +3 days, +7 days as secondary buttons (skip icon), each behind the confirmation dialog that says what the scheduler then does from the configured days ("waited 3 days: the scheduler sends the reminder once …", "waited 7 days: … marks the Order Draft Stalled and records a Salesforce Case …"). It moves the Conversation's waiting clock, not the system clock, and is audited as simulated; a skip answers with a toast. Outbound Requests are `outbound_card`s.
- **Outbox** (What would have been sent?): Outbound Requests newest first with a target filter and a summary line, each an `outbound_card` (target, Stubbed or Real, a Salesforce Case's state, time, a link to its Conversation and its payload); the summary line adds "N Cases to check by hand" in red with an alert icon when there are any; a second panel lists Agent Replies in a fixed-column table with a sticky header (time, Conversation, subject, intended and actual recipient, state chip) and counts the ones not confirmed as sent.
- **Agent** (How does the agent work, and where is each Conversation?): a live summary line (in progress, waiting for the Sender, ended per end state), the agent graph, "Recent Conversations" (a table; a row opens that Conversation's run) and "What each step does". With `?conversation=<id>` the title names the Conversation, the graph shows its path and a "Step by step" panel shows its Draft State, where it is now, why it went to a person, and its state timeline. A Conversation that no longer exists (deleted after the retention period) shows an amber callout above the overview, with status 404; one without step history says so in an empty state. Mail text, notes and reply bodies are never shown here. In the state timeline, a step that called the language model shows its tokens and estimated cost (coins icon) and the Knowledge Entries given to it (book icon, "title v3"); the run's meta list shows the Conversation's total ("Language-model cost": ≈ $, tokens, calls, including its mails' categorisation).
  The overview ends with **Language-model cost** (issue #12): "Today" (a budget meter, tokens against the token cap, calls, a status line once 80 % is used or the budget is reached), four stats (last 7 days, last 30 days, total since recording began with its start date, average per Conversation), the last 14 days as a bar list, cost by purpose over 30 days (a compact table in plain words: Categorising mail, Reading the mail, Choosing the Customer, Reading the answer, Knowledge search, Benchmark runs, Pseudonymising Feedback Cases), the most expensive Conversation (a link to its run), the daily limit with its recent changes (when, who, from, to) and "Change daily limit" behind the confirmation dialog, and the price list with source and date. All amounts are marked as estimates; the invoice is authoritative. With nothing recorded yet, an empty state says what will appear. A changed limit answers with a toast.
- **Knowledge** (What does the agent know?): a filter row switches between Entries and Proposals (with the open count). Entries: a search over title and text, then a table (title, kind chip, applies to, status chip with an amber "Not yet searchable" chip while the worker has not embedded the current version, last changed, "used N times" in the last 30 days). With no entry at all, the empty state explains what Knowledge Entries are for and offers "Create the first entry". An entry's page shows its text, details, Archive/Restore and the version history (every version, newest first, each expandable). The create/edit form has title, text (with a character count up to 2000), kind and applies-to; a save that races another edit answers "Someone changed this entry while you were editing" and keeps the text. Proposals: each open Knowledge Proposal shows source, rationale and a side-by-side diff (or "New entry — nothing yet" on the Current side), then Approve… and Reject… (optional reason), both behind the confirmation dialog; decided proposals stay listed below with decision, reason and who decided. Entry text is always escaped plain text. Below the entries, **Embedding model**: whether the embedding model is used now (online status, or degraded "Not used until <time>" with the reason and "Knowledge search uses titles only meanwhile"), the last check in plain words ("Available (HTTP 2xx)", "Refused by OpenAI (HTTP 4xx): this API project may not use the embedding model", "Failed (HTTP 5xx | timeout)", or a pending request) and "Check again now" (secondary, busy state while it waits up to 20 s for a worker's answer; CSRF, audited). Layout follows the rest of the app: a page head with "New Knowledge Entry" (plus icon) on the right, fixed-layout tables with a sticky header that stack into cards on phones, open proposals as raised cards (`stack--cards`, book icon in the title) with the diff on a recessed sheet, empty states with an icon and one action, and running text (entry text, rationale, the form) stopping at `--measure`.
- **Feedback** (What did the agent get wrong, and is it fixed?): a page head, then two filter rows stacked (status with counts; stage), then the Feedback Cases in a fixed-column table with a sticky header that stacks into cards on phones (case id with the flag icon, reported — relative and exact time —, stage, what was wrong, status chip with "Being pseudonymised" or a red "Blocked" chip, latest Benchmark result chip). Empty states carry an icon and one link (to the Inbox, or back to the open cases). "Mark as incorrect" (quiet, flag icon) sits in the page head of an Inbound Mail and of a Conversation, and in the run meta of the Agent page's Conversation view, which also lists that Conversation's Feedback Cases with their status chips (or "No Feedback Case yet"). It opens a two-step form: choose what was wrong (choice list; for a Conversation also which mail), then what would have been right for that stage (expected Category; the candidates the agent saw plus "None of these" and "It should have been unclear"; only the order details that were wrong; whether it should have asked; the reply's meaning) and an optional note (character count up to 500). A case page shows only pseudonymised text: what went in, knowledge and prompt versions, then "What the agent did" next to "What would have been right" using the diff (labels "What the agent did" / "What would have been right" when stacked below 860 px), the latest Benchmark result per field; its page head holds Mark addressed… (secondary, check icon) or Reopen…, Dismiss… (quiet, archive icon; a reason chosen from a fixed list, never free text; a danger button inside), Mark addressed… only on an open case and Back, each behind the confirmation dialog; a status change shows as a callout. While a case is being pseudonymised the page refreshes itself every 3 s. The Benchmark panel has Run Benchmark… (the confirmation names the number of cases, the expected model calls and that they count against today's budget), a progress bar (the budget meter's bar) while a run is queued or running (refreshing every 3 s), and the history as a fixed-column table: score as "passed of scored · %", an amber "Stopped: daily budget" chip with "N of M scored, K not replayed" for a run the budget ended, change against the baseline run, regressions as a red chip with the case ids on a red-tinted row, the estimated cost ("not recorded" for a run replayed on a developer machine), and a "What-if" chip for runs with open proposals or working-copy prompts.
- **Architecture.** A status summary line, the "Worker scaling" strip, the system graph, and "What each component does" as a multi-column list. The strip is a strong glass panel: the status phrase, the five numbers as `stat`s (the cost section's raised sheets) and the two sparklines in one row on wide screens, stacked below 1180 px. With developer tools switched on a "Send a burst of test mail" panel (amber rim, "Developer tool" chip) sits beside the strip from 1500 px (below it on narrower screens): three sizes (20, 50, 100 test mails; secondary, mail icon), each behind the confirmation dialog stating the count and that a stand-in, not the language model, categorises the mail and that it never starts a Conversation; while burst mail exists, its count and "Remove burst mail" (quiet trigger, archive icon; a danger button in its confirmation dialog). The result is a toast ("50 test mails queued. Watch the Workers scale.").
- **Errors.** One centred panel: an icon, what happened, what to do next, one button.

## Behaviour

- **Feedback within 100 ms.** Buttons show a busy state while an htmx request runs (`htmx-request` class, styled in `components.css`); never a blocking spinner over the page. htmx is configured with `includeIndicatorStyles: false` (the `htmx-config` meta tag in `base.html`) because it would otherwise inject a `<style>` element, which the Content Security Policy blocks. A plain form marked `data-busy-on-submit` shows the same busy state on its submit button until the next page arrives.
- **Live parts** refresh with `hx-trigger="every Ns"`: status and the Agent page 5 s, lists 10 s. A refresh must not move anything that did not change: a graph's line layer sits outside the swapped fragment and is replaced out of band only when its layout key changes, so running dots and lines never stutter. A fragment that fails to refresh keeps its last content and shows an `unknown` status.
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
- [ ] Anything a page keeps after the retention purge holds no mail content or Sender data: language-model cost rows (`llm_usage`) are kept with their Conversation and Inbound Mail links set to null, so totals stay right while the mail is gone.
