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
| Filter row | `filter_row(options, current, href, param, label, extra)` | A row of pill links above a list (Inbox views, Outbox targets). `extra` keeps another filter on every link (e.g. `stage=details`), so two rows combine. Plain links (`?param=value`), so a filter survives a reload and works without JavaScript; the current one has `aria-current="true"` and the green tint. A list that is live-refreshed keeps its filter in the `hx-get` URL. |
| Empty state | `empty(title, hint)` | A sentence saying what will appear here and why it is empty. |
| Toast | `toast(message, tone)` | Top-right, auto-dismiss 4 s, for the result of an action. |
| Timeline | `timeline(items)` | Conversation page: the Conversation's mails in time order. Inbound Mail on the left (white card; a synthetic one from the dev tool carries an amber "Simulated" chip), Agent Reply on the right (blue-50 card) with its intended and actual recipient and its delivery state chip (Sent green, Refused amber, Failed red). Bodies are shown as escaped plain text, including the test-mode banner. Cards take 78 % of the width (`--timeline-width`), the full width below 860 px. |
| Payload | `payload(text, mode=None)` | Monospace block, always escaped. `mode` `"Stubbed"` or `"Real"` adds the chip (Outbound Requests); `None` for a message shape (field names and types only). In a list (Conversation page, Outbox) it sits on a white inset with its own horizontal scroll, so a wide payload never widens the page. |
| System graph | `graph_node(p)`, `graph_edge(e)`, `graph_edge_path(e)` | Architecture page only. `p` is a placed node, `e` a placed edge (`src/alc/web/graph_layout.py`). See below. |
| Select field | `select_field(label, name, options, value, hint, error)` | A native `<select>` (in `field.html`) with the same label, hint and error layout as `field`. `options` is a list of (value, label). |
| Character count | `char_count(for_id, current, maximum)` | Under a textarea with a limit: "n / max characters", rendered by the server and updated while typing (`static/js/app.js`, `aria-live="polite"`); turns red above the limit. |
| Confirmation dialog | `confirm_dialog(label, action, csrf_token, message, confirm_label, kind)` | The inline glass dialog for destructive or outward actions. A `<details>` element: its summary is the trigger button (label ends in "…"); opened, a strong glass card states exactly what will happen and holds the form with the confirming button and Cancel. Extra form fields (e.g. an optional reason) come from `{% call %}`. Works without JavaScript; Cancel and Escape close it. |
| Diff | `diff_side(side, empty_label)` | One side of a word diff (`alc.domain.knowledge.word_diff`) inside a `.diff` grid of rows (label, Current, Proposed). Removed words: red tint and struck through on the Current side; added words: green tint and underlined on the Proposed side; each also carries a visually hidden "[removed: …]" / "[added: …]" marker, so the change is never colour-only. Below 860 px each row stacks, with Current and Proposed labels. Text is escaped. |
| Choice list | `choices(legend, name, options, value, error, hint)` | Radio options in a `<fieldset>` with a legend (`choices.html`): each option is a whole-row target of at least 40 px with an optional hint line; the checked one has the green tint. For a short list of mutually exclusive answers (what was wrong, which candidate was right). Error below in red with an icon, like `field`. |

### System graph

The Architecture page is a node-and-edge graph, not a grid of cards.

- **Nodes** (`graph_node(p)`) are compact glass tiles (name, status, a detail line, and optional note lines) placed on a left-to-right flow: Mailbox → Poller → Queue → Workers → Database, with the UI and external systems attached to the nodes they talk to. Every running replica of a service is its own node (Worker 1, Worker 2, …), capped at the desired replica count when Kubernetes reports it (the newest healthy heartbeats win), so a pod that was just replaced does not show as an extra tile. A service at zero replicas shows one dashed node labelled "Scaled to zero".
- **Details are short and human.** A detail line is a headline ("Last call failed"); the reason goes on its own note line as a short phrase ("Rate limit reached", "Not authorised (HTTP 401)"), never a raw error class name. Notes also carry counts that need attention, such as "2 mails could not be categorised" on OpenAI. Text wraps at word boundaries inside the narrow tile; a word is broken only when it cannot fit on a line at all.
- **Edges** (`graph_edge_path(e)` draws the line and dots, `graph_edge(e)` the label) are thin curved SVG lines in `--graph-edge`. **Every** edge has its own label naming what travels along it, including each copy of an edge repeated per replica (Queue → Worker 1, Queue → Worker 2, …), and each label is a focusable button whose `payload` popover shows the shape of that message (field names and types only, never real values). Labels sit on their own line and never on top of each other or of a tile.
- **Traffic** is shown by small dots travelling along an edge in its direction: green for mail moving forward, blue for reads. Dots run only on edges whose both ends are online, at a gentle pace (about 3 s per edge, one or two dots), and faster only while the queue has mail waiting. Edges to components that are offline or not connected yet are dashed and still.
- **Stubbed** edges (an Outbound Request that is recorded, never sent, e.g. Worker → MyNature) are dashed in amber (`--graph-edge-stubbed`), still, and labelled "recorded only". The target node itself is a normal tile with its live status ("N requests recorded, none sent"). Only components not connected yet (Salesforce) are dashed tiles with a grey dashed "later" edge.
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
- **Conversation** (What is this Order Draft?): the Order Draft's fields and Draft State next to its Outbound Requests, then the timeline. With developer tools switched on (`DEV_TOOLS_ENABLED`, off by default) a "Simulate Sender reply" form at the bottom adds a synthetic Inbound Mail; it is marked Simulated everywhere.
- **Knowledge** (What does the agent know?): a filter row switches between Entries and Proposals (with the open count). Entries: a search over title and text, then a table (title, kind chip, applies to, status chip with an amber "Not yet searchable" chip while the worker has not embedded the current version, last changed, "used N times" in the last 30 days). With no entry at all, the empty state explains what Knowledge Entries are for and offers "Create the first entry". An entry's page shows its text, details, Archive/Restore and the version history (every version, newest first, each expandable). The create/edit form has title, text (with a character count up to 2000), kind and applies-to; a save that races another edit answers "Someone changed this entry while you were editing" and keeps the text. Proposals: each open Knowledge Proposal shows source, rationale and a side-by-side diff (or "New entry — nothing yet" on the Current side), then Approve… and Reject… (optional reason), both behind the confirmation dialog; decided proposals stay listed below with decision, reason and who decided. Entry text is always escaped plain text.
- **Outbox** (What would have been sent?): Outbound Requests newest first with a target filter, each marked "would have been sent" with its Stubbed payload; a second panel lists Agent Replies with their state.
- **Feedback** (What did the agent get wrong, and is it fixed?): two filter rows (status with counts; stage), then the Feedback Cases (short id, reported, stage, what was wrong, status chip with "Being pseudonymised" or a red "Blocked" chip, latest Benchmark result chip). "Mark as incorrect" on an Inbound Mail and on a Conversation opens a two-step form: choose what was wrong (choice list; for a Conversation also which mail), then what would have been right for that stage (expected Category; the candidates the agent saw plus "None of these" and "It should have been unclear"; only the order details that were wrong; whether it should have asked; the reply's meaning) and an optional note (character count up to 500). A case page shows only pseudonymised text: what went in, knowledge and prompt versions, then "What the agent did" next to "What would have been right" using the diff (labels "What the agent did" / "What would have been right" when stacked below 860 px), the latest Benchmark result per field, and Dismiss… (reason required), Mark addressed… or Reopen…, all behind the confirmation dialog. While a case is being pseudonymised the page refreshes itself every 3 s. The Benchmark panel has Run Benchmark… (the confirmation names the number of cases and the expected model calls), a progress bar while a run is queued or running (refreshing every 3 s), and the history: score as "passed of scored · %", change against the baseline run, regressions as a red chip with the case ids on a red-tinted row, and a "What-if" chip for runs with open proposals or working-copy prompts.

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
