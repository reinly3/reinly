# 2.3.2 — Design System

Status: DRAFT for design review (M1).

- Tokens (source of truth): [`tokens.css`](tokens.css)
- Used by the clickable wireframe: [`prototype/index.html`](prototype/index.html)
- `scripts/validate_design.py` checks that the prototype uses the same token values and that every text/background pair below meets **WCAG AA (≥ 4.5:1)** in both themes.

## 1. Design intent

Reinly is used by people deciding whether an AI agent may do something irreversible. The interface should feel like a **calm control room**: quiet neutrals, very few colours, and colour reserved for risk and emergencies. The point is that when something is red, it matters.

Three principles:

1. **Show the exact thing.** Approvers always see the exact payload and its hash, not a summary. Agent-written text is visibly fenced off as untrusted.
2. **Colour is never the only signal.** Every risk category has an icon, a label and a colour (WCAG 1.4.1; also needed for colour-blind users).
3. **Emergency controls are always one click away.** The stop control lives in the top bar on every page and on every screen size, and it is the only solid red button in the product.

The one memorable element is the **decision path**: a row of seven dots on every action, showing where it went (logged → kill switch → policy → risk → decision → human → executed) and where it stopped. Everything else stays restrained.

## 2. Colour

### Neutrals and interactive

| Token | Light | Dark | Use |
|---|---|---|---|
| `--color-canvas` | `#f6f8fa` | `#0d1117` | Page background |
| `--color-surface` | `#ffffff` | `#161b22` | Panels, tables, drawers |
| `--color-border` | `#d0d7de` | `#30363d` | Dividers, table rules |
| `--color-text` | `#1b1f24` | `#e6edf3` | Body text |
| `--color-text-muted` | `#57606a` | `#9aa5b1` | Secondary text |
| `--color-primary` | `#2550d9` | `#6d93ff` | Links, primary buttons, focus ring |
| `--color-danger` | `#b3151b` | `#f05a60` | Stop-all button, destructive confirmations only |

### Risk categories

| Category | Foreground / background (light) | Icon | Meaning shown to users |
|---|---|---|---|
| LOW | `#156140` / `#e3f4ea` | check | "Ran automatically" |
| MEDIUM | `#7a4d00` / `#fff3d6` | clock | "Asked a human" |
| HIGH | `#a11a12` / `#fde8e6` | warning triangle | "Flagged for a human" |
| PROHIBITED | `#ffffff` / `#5c1530` (solid) | no-entry | "Blocked by policy" |

PROHIBITED is the only **solid** badge. It reads as final and is distinct from HIGH even in greyscale.

### Contrast (checked in CI)

Pairs checked in both themes: text on surface and canvas; muted text on surface and canvas; primary on surface; inverse text on primary; each risk foreground on its background; status colours on surface; inverse text on danger; danger on surface. All are ≥ 4.5:1. The lowest is dark-theme danger on surface, at about 5.2:1.

## 3. Typography

| Role | Family | Why |
|---|---|---|
| Interface | **Public Sans** (fallback: system-ui) | An open-source typeface designed for government services: neutral, very legible at small sizes, and a quiet nod to "governance" without being decorative |
| Payloads, hashes, resource strings, IDs, timestamps | **IBM Plex Mono** (fallback: ui-monospace) | Used only for machine values people must read exactly, never for decorative labels |

Scale (px): 12 · 13 · 14 (body) · 16 · 20 · 28. Weights 400, 500 and 600 only. Sentence case everywhere, with no all-caps labels. Numbers in metrics use tabular figures.

## 4. Spacing, shape, elevation

- Spacing scale: 4 · 8 · 12 · 16 · 24 · 32.
- Radius: 4 px for controls, 8 px for panels, pill for badges. Shape follows hierarchy, so not everything gets the same radius.
- Shadows only on overlays (drawers, modals). Panels are separated by borders, not shadows.

## 5. Core components (built in 13.1.2)

| Component | Notes |
|---|---|
| Risk badge | Icon + label + colour; optional score in mono beside it |
| Decision path | 7 dots: passed (filled), waiting (amber ring), stopped here (solid with halo), failed (red), not reached (dashed). Has an `aria-label` with the stage summary. |
| Status text | Coloured text, not a badge, so the table doesn't become a wall of pills |
| Ledger strip | One bordered strip with dividers for the overview numbers, deliberately not a grid of identical cards |
| Data table | Sticky header, row click opens a drawer, mono for resource strings, horizontal scroll on small screens |
| Drawer | Right-side detail for actions, approvals and agents; Esc closes it |
| Payload block | Mono, wraps long lines, copy button (13.5.2) |
| Untrusted box | Dashed border, with the heading "Agent's own explanation (untrusted)" |
| Confirmation modal | Red top rule; requires a reason and typed confirmation; the primary button stays disabled until both are valid |
| Toast | One line, names what happened using the same verb as the button ("Approved", "Suspended") |

## 6. Writing rules

- Name things as users see them: "Pending approvals", "Live activity", "Stop all agents", not "Approval queue service" or "Kill switch (global)".
- Buttons say what happens: "Approve this action", "Suspend coder", "Save version 4".
- Errors say what happened and what to do, without apologising.
- Agent-supplied text is always labelled as untrusted.

## 7. Accessibility floor

- WCAG 2.1 AA contrast (checked in CI) and visible keyboard focus (2 px primary outline).
- All interactive elements are reachable by keyboard; Esc closes overlays; modals focus their first field.
- `prefers-reduced-motion` turns off drawer animation.
- Layout works from 390 px wide: navigation becomes a horizontal scroller, tables scroll sideways, and the stop button stays visible in the top bar.
