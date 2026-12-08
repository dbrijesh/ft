# Design guide: eTreasury customer portal and bank back office

Give this file to another app or designer to build something with the same look and feel. It describes the tokens, layout, components and writing style used by the portal. Values are exact; copy them as written.

**In one line:** a calm, dense, white "ledger" for treasury work. White surfaces, one green brand colour, slate for bank staff, plain words, numbers that line up, and nothing decorative.

---

## 1. Principles

1. **Calm and dense.** Treasury users read tables all day. Use small type (14px), tight rows, thin borders and almost no shadow. White space is used to group, not to decorate.
2. **Colour carries meaning only.** Green means healthy or primary action. Orange or red means a shortfall or an error. Amber means "needs attention". Blue means information. Slate marks bank-staff structure. Never use colour for decoration.
3. **Never colour alone.** Every status has text as well as a colour. Links inside sentences are underlined. Errors have an icon and words.
4. **Money is exact.** Amounts are right-aligned, use tabular figures, show the currency, and show debits in red.
5. **Plain, short copy.** Say what happened, why, and what to do next. No jargon in messages. Buttons are verbs ("Send for approval", "Check file").
6. **Accessible by default.** WCAG AA contrast, visible focus ring, full keyboard use, a "Skip to main content" link, reduced-motion respected.
7. **Same shell everywhere.** The customer portal and the bank back office share one component set. Only the header colour and the menu change.

---

## 2. Colour tokens

Define these as CSS variables on `:root` and refer to them everywhere. The page background is white; the brand green is `#54B848`, but text and button greens are darkened so they pass contrast on white.

```css
:root {
  /* brand green scale */
  --brand-50:#f1faf0;  --brand-100:#ddf4db; --brand-200:#bde8b8; --brand-300:#94d98d; --brand-400:#6fca66;
  --brand-500:#54b848; /* the brand colour: logo, scroll bars, accents */
  --brand-600:#2f7d27; /* buttons and links (5.1:1 on white) */
  --brand-700:#2d7326; --brand-800:#265d21; --brand-900:#1f4a1c;

  /* text */
  --ink:#1c2b1a; --ink-soft:#3a4940; --ink-muted:#5e6b5c;

  /* lines and surfaces */
  --line:#e3e9e5; --line-strong:#c9d3cd;
  --surface:#ffffff; --surface-alt:#f6f9f7; --surface-sunken:#eef3f0;

  /* status */
  --ok:#1f7a2c;   --ok-bg:#e6f5e8;
  --warn:#8a5a00; --warn-bg:#fff3d6;
  --bad:#b3261e;  --bad-bg:#fde8e6;
  --info:#1d5fa8; --info-bg:#e5effa;

  --slate-header:#2b3440;           /* bank staff header */
  --focus:0 0 0 3px rgba(84,184,72,.45);
  --gutter:16px; --radius:.5rem;
}
```

**Analytics pages** ("calm ledger, live signal") add a few more tokens: page background `#f4f7f3`; greens `#1f5c1a #2e7d25 #54b848 #9ed593 #ddf1d9 #f1f9ef`; shortfall orange `#9a3412 / #e8590c / #fff1e8`; warning `#7a4f00 / #fff6db`; slate `#334155`; dark `#0f1a0e`; card border `#e3e8e2`.

**Chart series palette (in order):** `#378a2e #54b848 #1d5fa8 #8a5a00 #6b4fbb #b3261e #0f7c8a #7a8a2e`.

**Status to tone:** completed, acknowledged, approved, active, paid, posted, low = **ok**. Pending approval, on hold, held, suspended, medium, reversed = **warn**. Rejected, failed, returned, locked, high, critical = **bad**. Transmitted, scheduled, screening, running, float = **info**. Draft, cancelled, expired, queued, memo = **neutral**.

---

## 3. Typography

| Use | Font | Notes |
|---|---|---|
| Body, tables, forms | **Inter** 400 / 500 / 600 / 700 | `system-ui, Segoe UI, Roboto, sans-serif` as fallback |
| Big numbers, card titles on analytics pages | **Space Grotesk** 500 / 600 / 700 | tabular figures |
| Code, ids | `ui-monospace, SFMono-Regular, Menlo` | |

Load from Google Fonts: `Inter:wght@400;500;600;700` and `Space+Grotesk:wght@500;600;700`.

- Base size **14px**, line-height **1.45**, antialiased.
- `h1` 20px / 600 / tight tracking. `h2` 18px / 600. `h3` 16px / 600. Card titles 14px / 600.
- Table headers: 12px, 600, **uppercase**, wide tracking, muted ink.
- Form labels: 12px, 600, `ink-soft`. Help text 12px muted. Error text 12px red.
- Big KPI: 24px / 600 on standard KPI tiles; 34px / 600 Space Grotesk on analytics pages.
- All numbers use `font-variant-numeric: tabular-nums` and are right-aligned in tables.

---

## 4. Spacing, shape, elevation

- Page padding 16px on phones, 24px from 640px up. Content gap 12 to 16px.
- Radius: controls 8px, cards 12px, analytics cards 14px, modals 16px, chips fully round (999px).
- Borders are 1px `--line`; controls use `--line-strong`.
- Shadows are tiny: `card: 0 1px 2px rgba(16,24,40,.05), 0 1px 3px rgba(16,24,40,.06)`; popovers and modals `pop: 0 8px 24px rgba(16,24,40,.14)`.
- Table row padding: **8px** (comfortable) or **4px** (compact). Offer a density toggle.
- Scroll bars are thin and green (thumb `--brand-500`, track `--surface-sunken`).
- Selection colour `--brand-200`.

---

## 5. Page layout

```
┌──────────────────────────────────────────────────────────────────────┐
│ Header 56px, sticky: [menu] [logo+name]  [search Ctrl+K]  [company] [alerts] [Assistant] [user] │
├────────────┬─────────────────────────────────────────────────────────┤
│ Sidebar    │ Main: padding 16/24                                      │
│ 256px      │  Page header: H1 + one-line subtitle (left), actions (right) │
│ sticky,    │  Tabs (optional)                                         │
│ scrolls    │  Cards / tables / forms                                  │
└────────────┴─────────────────────────────────────────────────────────┘
```

- **Header** is white with a bottom border for clients. For **bank staff it is slate `#2b3440` with white text** and reads "{Bank} Back Office". Logo is a 28px rounded square in brand green with a white "e", then the name.
- **Sidebar** (256px, from 1024px up; a slide-over drawer below that). Groups have a 18px line icon, label, and a chevron. A group with one item is a direct link. Open groups show an indented list with a left border. **Active item: `--brand-50` background, `--brand-800` text, medium weight.** Hover: `--surface-alt`. Inactive text: `ink-soft`.
- **Page header**: title (truncates), optional subtitle in muted 14px, actions on the right, a back link ("← Label") above the title when needed. Every page has a Help button that opens a side help panel.
- **Banners** under the header: amber for "viewing as someone, read-only", light blue for non-production environments.
- Icons: **Lucide**, 18px in the menu, 14 to 16px in controls, always `aria-hidden` when next to text.

---

## 6. Components

**Button** (`.btn`): inline-flex, gap 8px, 8px radius, 1px `line-strong` border, white background, 14px / 500, padding 8×14, **min-height 36px**, card shadow, hover `surface-alt`, disabled 50% opacity and not-allowed cursor.
Variants add to the base class (always keep the base): **primary** (`border/bg brand-600`, white text, hover `brand-700`), **danger** (`bad` fill, white), **ghost** (transparent, no border or shadow, hover `surface-sunken`), **small** (padding 4×10, 12px text, min-height 28px). One primary button per view or dialog. Dialog footer: secondary on the left of primary, primary on the right.

**Input / select / textarea** (`.input`): full width, 8px radius, `line-strong` border, white, 14px, min-height 36px, muted placeholder. Invalid: red border plus an error line under it. Label sits above (12px / 600). Help text below in muted 12px.

**Card**: white, 1px `line` border, 12px radius, card shadow. Optional header row (title 14px / 600 left, actions right, bottom border) and 16px body padding.

**KPI tile**: a card with a 12px uppercase muted label, a 24px / 600 tabular value, and an optional muted sub-line. Value turns red or green for bad or good.

**Data table**: header row `surface-alt` with uppercase 12px muted headings; cells 14px with bottom `line` border; numbers right-aligned and tabular; sortable headers; column picker; sticky header on long tables; row click opens a drawer or detail page; empty state has a short title and one line telling the user what to do; loading uses skeleton rows. Money cells use the Money component.

**Badge / chip**: fully round, 12px / 500, padding 2×8, tone background plus tone text (see status map). Always contains words.

**Alert**: 8px radius, 1px border, 12px padding, icon at left (check, triangle, octagon, info), bold title, soft body, optional action at right. `ok` = brand-50 / brand-200 border; `warn` = warn-bg / amber border; `bad` = bad-bg / red border with `role="alert"`; `info` = info-bg.

**Tabs**: underline style. Active tab has a 2px `brand-600` bottom border and `brand-700` text; inactive is muted and darkens on hover. Optional count pill (`surface-sunken`). Arrow keys move between tabs.

**Modal**: white, 16px radius, `pop` shadow, backdrop `rgba(0,0,0,.35)`, sizes sm / md / lg / xl, max height 92vh with scrolling body, footer with actions. On phones it becomes a bottom sheet with rounded top corners. Focus is trapped; Esc closes.

**Drawer**: right-hand panel (default max 36rem) for details and help.

**Toast**: short confirmation after an action ("Test file made. It was not sent to the partner.").

**Key-value list**: two or three columns of small muted term over normal value, used for detail pages.

**Money**: `1,234.56 USD`, tabular, right-aligned; debits shown with a minus and in red (user can switch off); screen readers hear "debit".

**Charts** (Recharts): thin 2px lines, area fill at 15% opacity, no dots, axis ticks 11px muted `#5e6b5c`, axis line `#c9d3cd`, light grid, tooltip white with 1px border and 8px radius. Use the palette in section 2. Always include a legend and a text or table alternative.

**AI assistant panel**: slides in from the right; messages are plain text with **fact chips** (round, Space Grotesk, tabular) for every number. Clicking a chip opens a small green-tinted popover showing where the number came from. Proposals from the assistant show Accept and Reject and never apply on their own.

**Skeletons and motion**: a pale shimmer for loading; content fades in over ~450ms with a 6px rise. All motion is disabled when the user prefers reduced motion.

---

## 7. Content and tone

- Sentence case everywhere. No exclamation marks, no emoji.
- Titles are nouns ("Payment hub monitor"); buttons are verbs ("Check file", "Record call").
- Errors: what happened, then what to do. Example: "That reference or access code is not right. Check it and try again."
- Empty states: say why it is empty and give the next step. Example: "No exceptions. Every check passes."
- Confirmations say what changed and what happens next. Example: "Plan approved. Each step now waits for its own checker where one is needed."
- Where a second person must approve, say so on the button's result, not in a warning before.

---

## 8. Screen patterns to reuse

1. **Queue / list page**: page header, filter bar, data table, row opens a drawer.
2. **Detail page**: back link, header with status badge, key-value summary card, tabs for history, related items and actions.
3. **Form or wizard**: one column, labelled fields, inline errors, a sticky footer with Cancel and the primary action; long flows are numbered steps.
4. **Dashboard**: grid of KPI tiles above cards with charts; widgets can be added, moved and resized; each card has a title and a small action menu.
5. **Approval flow**: maker proposes, a different person approves; show who did what and when, and the reason.
6. **Console / monitor**: KPI row, then a table per area, with red or amber badges for anything off.

---

## 9. Responsive and accessibility rules

- Breakpoints: phone below 640px, tablet 640 to 1023px, desktop from 1024px (sidebar appears here). The sidebar becomes a drawer opened by a menu button.
- Tap targets at least 36px high (28px for dense table actions on desktop only).
- Visible focus ring on every interactive element: `box-shadow: 0 0 0 3px rgba(84,184,72,.45)`.
- Text contrast at least 4.5:1; non-text (borders of inputs, scroll thumb) at least 3:1.
- Every icon-only button has an `aria-label`. Tables have captions. Dialogs use `role="dialog"` and label themselves.
- An idle-timeout warning dialog with a seconds countdown before sign-out, and a "Stay signed in" button.

---

## 10. Suggested stack to match

React + TypeScript, Vite, Tailwind CSS (extend colours with the CSS variables above: `brand`, `ink`, `line`, `surface`, `ok/warn/bad/info`), Lucide icons, Recharts for charts, TanStack Query for data. Keep all colour and spacing in the tokens file so a new brand can be applied by changing the variables only.

Tailwind extension to copy:

```ts
colors: {
  brand: { 50:"var(--brand-50)", 100:"var(--brand-100)", 200:"var(--brand-200)", 300:"var(--brand-300)", 400:"var(--brand-400)", 500:"var(--brand-500)", 600:"var(--brand-600)", 700:"var(--brand-700)", 800:"var(--brand-800)", 900:"var(--brand-900)" },
  ink: { DEFAULT:"var(--ink)", soft:"var(--ink-soft)", muted:"var(--ink-muted)" },
  line: { DEFAULT:"var(--line)", strong:"var(--line-strong)" },
  surface: { DEFAULT:"var(--surface)", alt:"var(--surface-alt)", sunken:"var(--surface-sunken)" },
  ok:"var(--ok)", warn:"var(--warn)", bad:"var(--bad)", info:"var(--info)",
  slate: { header:"var(--slate-header)" },
},
fontFamily: { sans:["Inter","system-ui","Segoe UI","Roboto","sans-serif"], mono:["ui-monospace","SFMono-Regular","Menlo","monospace"] },
borderRadius: { xl:"0.75rem" },
boxShadow: { card:"0 1px 2px rgba(16,24,40,.05), 0 1px 3px rgba(16,24,40,.06)", pop:"0 8px 24px rgba(16,24,40,.14)" },
```

---

## 11. Where to look in this repo

- Tokens: `frontend/src/theme/tokens.css`; Tailwind config: `frontend/tailwind.config.ts`; global styles and `.btn`, `.input`, `.card`, `.chip`: `frontend/src/index.css`.
- Shell (header, sidebar, banners): `frontend/src/app/AppShell.tsx`; menus: `frontend/src/app/nav.ts`.
- Shared components: `frontend/src/components/ui/` (Layout, DataTable, Form, Overlay, Charts, Money).
- Standalone visual references: `docs/mockups/*.html` and the root `Main.html`, `Brief.html`, `Story.html`, `CashFlowStudio.html`.
