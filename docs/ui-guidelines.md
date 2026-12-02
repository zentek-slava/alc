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

## Tokens

All values live in `src/alc/web/static/css/tokens.css` as CSS custom properties. Templates and component styles use tokens only — **no raw hex values, pixel radii or shadows outside `tokens.css`**.

### Colour (from the Zentek brand)

| Token | Value | Use |
|---|---|---|
| `--zt-green-700` | `#008239` | Primary actions, active navigation |
| `--zt-green-500` | `#3da434` | Success, "online" |
| `--zt-green-400` | `#53ab7a` | Backdrop gradient, hover tints |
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

### Glass

| Token | Value |
|---|---|
| `--glass-bg` | `rgba(255,255,255,.58)` |
| `--glass-bg-strong` | `rgba(255,255,255,.78)` (tables, forms, long text) |
| `--glass-border` | `1px solid rgba(255,255,255,.85)` |
| `--glass-blur` | `blur(22px) saturate(160%)` |
| `--glass-shadow` | `0 0 0 1px rgba(0,78,145,.07), 0 1px 3px rgba(0,78,145,.08), 0 12px 36px rgba(0,78,145,.12), inset 0 1px 0 rgba(255,255,255,.95)` |
| `--glass-sheen` | `linear-gradient(135deg, rgba(255,255,255,.55) 0%, rgba(255,255,255,0) 45%)` |

The inset top highlight plus the diagonal sheen is what makes a panel read as glossy glass rather than a grey box. On the calm backdrop a white rim alone disappears, so the shadow starts with a faint blue hairline and a short contact shadow before the soft drop shadow. Where `backdrop-filter` is unsupported, panels fall back to `--glass-bg-strong`.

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
| `--graph-edge` | `rgba(61,143,209,.35)` | Edge lines (blue-400 at 35 %) |
| `--graph-edge-later` | `rgba(91,100,112,.35)` | Edges to components not connected yet |
| `--graph-edge-stubbed` | `rgba(238,168,92,.7)` | Stubbed edges (amber-500 at 70 %: recorded, never sent) |
| `--graph-edge-width` | `1.5px` | Edge stroke |
| `--graph-dash` | `5 5` | Dashed edges (offline, later) |
| `--graph-arrow` | `rgba(61,143,209,.6)` | Arrowheads |
| `--graph-dot-mail` | `var(--zt-green-500)` | Traffic dots, mail moving forward |
| `--graph-dot-read` | `var(--zt-blue-400)` | Traffic dots, reads |
| `--graph-dot-r` | `4px` | Dot radius |
| `--graph-node-shadow` | `0 1px 2px rgba(0,78,145,.08), 0 4px 14px rgba(0,78,145,.1)` | Node tiles (lighter than panels) |
| `--graph-label-bg` | `rgba(255,255,255,.92)` | Edge labels |
| `--graph-pop-bg` | `var(--zt-white)` | Payload popover |
| `--graph-pop-shadow` | `0 12px 32px rgba(0,78,145,.2)` | Payload popover |
| `--graph-pop-width` | `460px` | Popover maximum width |

The favicon (`static/img/favicon.svg`, a white envelope on `--zt-green-700`) is an image file and cannot read CSS tokens; it is the one place outside `tokens.css` where a brand hex value is written out.

### Shape, space, type

- Radius: `--radius-lg: 24px` (panels), `--radius-md: 14px` (buttons, inputs, rows), `--radius-pill: 999px` (chips, status).
- Spacing scale: `4, 8, 12, 16, 24, 32, 48` px as `--space-1 … --space-7`. Panel padding is `--space-5`.
- Type: **Montserrat** for headings (600), **Roboto** for body (400/500), both self-hosted. Sizes `13 / 15 / 17 / 22 / 30` px. Body is 15 px, line-height 1.55. Numbers in tables use tabular figures.
- Layout: left navigation rail (glass, 232 px), content column uses the full remaining width (no maximum); long text lines inside panels are capped at about 90 characters instead. Below 860 px the rail becomes a top bar.

## Components

Defined once as Jinja macros in `src/alc/web/templates/components/` and styled in `components.css`. Pages compose these; they do not restyle them.

| Component | Macro | Notes |
|---|---|---|
| Panel | `panel(title, actions)` | The glass surface. `strong=True` for tables and forms. |
| Button | `button(label, kind)` | `primary` (green gradient, glossy), `secondary` (glass, blue text), `quiet` (text only), `danger`. Min height 40 px. |
| Status | `status(state, label)` | Dot + word. States: `online`, `degraded`, `offline`, `unknown`. Online dot pulses gently. |
| Chip | `chip(label, tone)` | Category and Draft State. Tones: `green`, `blue`, `amber`, `red`, `neutral`. |
| Table | `table(columns)` | Rows are 52 px, hover tint, whole row clickable. |
| Field | `field(label, name, …)` | Label above, hint below, error below in red with an icon. |
| Textarea field | `textarea_field(label, name, value, hint, error, rows, maxlength)` | The multi-line field (in `field.html`): same label, hint and error layout as `field`; resizable vertically only. |
| Filter row | `filter_row(options, current, href, param, label)` | A row of pill links above a list (Inbox views, Outbox targets). Plain links (`?param=value`), so a filter survives a reload and works without JavaScript; the current one has `aria-current="true"` and the green tint. A list that is live-refreshed keeps its filter in the `hx-get` URL. |
| Empty state | `empty(title, hint)` | A sentence saying what will appear here and why it is empty. |
| Toast | `toast(message, tone)` | Top-right, auto-dismiss 4 s, for the result of an action. |
| Timeline | `timeline(items)` | Conversation page: the Conversation's mails in time order. Inbound Mail on the left (white card; a synthetic one from the dev tool carries an amber "Simulated" chip), Agent Reply on the right (blue-50 card) with its intended and actual recipient and its delivery state chip (Sent green, Refused amber, Failed red); a reminder also carries a blue "Reminder" chip. Bodies are shown as escaped plain text, including the test-mode banner. Events are centred, on a dashed strong-glass strip with a chip and one sentence: the Order Draft becoming Stalled (red "Stalled" chip, with the Draft State it waited in) and a "Skip time" use (amber "Simulated" chip). Cards take 78 % of the width (`--timeline-width`), the full width below 860 px. |
| Inline confirmation | `inline_confirm(label, confirm_label, action, csrf_token, fields)` | For an outward or destructive action (see Behaviour). The trigger is a secondary button (a `<details>` summary); opening it shows a glass dialog with one sentence stating exactly what will happen and the confirming primary button, which posts `fields` with the CSRF token. Works without JavaScript; several sit side by side in a wrapping row. |
| Payload | `payload(text, mode=None)` | Monospace block, always escaped. `mode` `"Stubbed"` or `"Real"` adds the chip (Outbound Requests); `None` for a message shape (field names and types only). In a list (Conversation page, Outbox) it sits on a white inset with its own horizontal scroll, so a wide payload never widens the page. |
| System graph | `graph_node(p)`, `graph_edge(e)`, `graph_edge_path(e)` | Architecture page only. `p` is a placed node, `e` a placed edge (`src/alc/web/graph_layout.py`). See below. |

### System graph

The Architecture page is a node-and-edge graph, not a grid of cards.

- **Nodes** (`graph_node(p)`) are compact glass tiles (name, status, a detail line, and optional note lines) placed on a left-to-right flow: Mailbox → Poller → Queue → Workers → Database, with the UI and external systems attached to the nodes they talk to. Every running replica of a service is its own node (Worker 1, Worker 2, …), capped at the desired replica count when Kubernetes reports it (the newest healthy heartbeats win), so a pod that was just replaced does not show as an extra tile. A service at zero replicas shows one dashed node labelled "Scaled to zero".
- **Details are short and human.** A detail line is a headline ("Last call failed"); the reason goes on its own note line as a short phrase ("Rate limit reached", "Not authorised (HTTP 401)"), never a raw error class name. Notes also carry counts that need attention, such as "2 mails could not be categorised" on OpenAI. Text wraps at word boundaries inside the narrow tile; a word is broken only when it cannot fit on a line at all.
- **Edges** (`graph_edge_path(e)` draws the line and dots, `graph_edge(e)` the label) are thin curved SVG lines in `--graph-edge`. **Every** edge has its own label naming what travels along it, including each copy of an edge repeated per replica (Queue → Worker 1, Queue → Worker 2, …), and each label is a focusable button whose `payload` popover shows the shape of that message (field names and types only, never real values). Labels sit on their own line and never on top of each other or of a tile.
- **Traffic** is shown by small dots travelling along an edge in its direction: green for mail moving forward, blue for reads. Dots run only on edges whose both ends are online, at a gentle pace (about 3 s per edge, one or two dots), and faster only while the queue has mail waiting. Edges to components that are offline or not connected yet are dashed and still.
- **Stubbed** edges (an Outbound Request that is recorded, never sent, e.g. Worker → MyNature) are dashed in amber (`--graph-edge-stubbed`), still, and labelled "recorded only". The target node itself is a normal tile with its live status ("N requests recorded, none sent"). Components not connected yet would be dashed tiles with a grey dashed "later" edge (none at the moment).
- **Switched** writes: Scheduler → Salesforce is labelled "Case on Stalled". While the Case switch is off (or its state is not reported yet) it is drawn like a Stubbed edge (dashed amber, still) and the Salesforce tile says "Switch off — N Cases recorded, none sent"; while it is on the edge is solid (`gedge--write`, no dots: Cases are rare) and the tile says "N Cases created", with a failed call's reason as a note. Salesforce sits under the Scheduler, whose timer pass asks for the Case.
- Under `prefers-reduced-motion` there are no dots; direction is shown by arrowheads only.
- Below 860 px the graph becomes a vertical flow in the same order.

### Fixed tone mapping

| Category | Tone | | Draft State | Tone |
|---|---|---|---|---|
| New Order Request | green | | Resolving Customer, Collecting Details | blue |
| Order Change/Cancellation | blue | | Awaiting Confirmation | amber |
| Reklamation | amber | | Confirmed | green |
| General Inquiry | neutral | | Declined | neutral |
| Not Relevant | neutral | | Stalled, Handed to Human | red |

### Pages

- **Inbox** (What came in?): every Inbound Mail with its Category chip and, once it belongs to a Conversation, the Draft State chip. Filter row: All, Needs a person (Handed to Human, Stalled), Waiting for Sender, Confirmed. A row opens its Conversation when it has one, otherwise the Inbound Mail.
- **Conversation** (What is this Order Draft?): the Order Draft's fields and Draft State next to its Outbound Requests (a Real one shows its Case id as text, never a link), then the timeline. With developer tools switched on (`DEV_TOOLS_ENABLED`, off by default) a "Simulate Sender reply" form at the bottom adds a synthetic Inbound Mail; it is marked Simulated everywhere. Below it a "Skip time" panel in the same style offers +1 day, +3 days and +7 days as inline confirmations while the Order Draft waits for the Sender (otherwise an empty state says why there is nothing to skip); a skip moves only this Conversation's waiting clock, shows a toast and appears in the timeline as Simulated.
- **Outbox** (What would have been sent?): Outbound Requests newest first with a target filter (MyNature, Zentek Connect, Salesforce), each marked "would have been sent" with its Stubbed payload, or, for a Real Salesforce Case, "sent as Case <id>" with the Real chip (the id is text, not a link); a second panel lists Agent Replies with their state.

## Behaviour

- **Feedback within 100 ms.** Buttons show a busy state while an htmx request runs (`htmx-request` class, styled in `components.css`); never a blocking spinner over the page. htmx is configured with `includeIndicatorStyles: false` (the `htmx-config` meta tag in `base.html`) because it would otherwise inject a `<style>` element, which the Content Security Policy blocks.
- **Live parts** refresh with `hx-trigger="every Ns"`: status 5 s, lists 10 s. A fragment that fails to refresh keeps its last content and shows an `unknown` status.
- **Destructive or outward actions** (approve a Knowledge Proposal, skip time, anything that triggers a Real Outbound Request) ask for confirmation in an inline glass dialog that states exactly what will happen.
- **Mail content is untrusted.** It is always rendered escaped as text, never as HTML.
- **Errors** say what happened and what to do next, in one sentence. No stack traces, no codes alone. Example: after five failed sign-ins in 15 minutes the login form answers "Too many failed sign-ins. Wait 15 minutes, then try again."

## Accessibility

- Text contrast at least 4.5:1 against the *lightest* state of the glass behind it; use `--glass-bg-strong` wherever that is in doubt.
- Visible focus ring on every interactive element: `2px solid var(--zt-blue-400)`, offset 2 px.
- Full keyboard operation; the navigation rail is a `<nav>` landmark; live regions use `aria-live="polite"`.
- Targets at least 40 × 40 px.

## Checklist for every UI change

- [ ] Uses existing component macros; any new component is added to this document.
- [ ] No raw colours, radii or shadows outside `tokens.css`.
- [ ] Labels use glossary terms.
- [ ] Empty, loading and error states exist.
- [ ] Works by keyboard, with reduced motion, and at 860 px width.
- [ ] Verified in Chrome with a screenshot attached to the pull request.
