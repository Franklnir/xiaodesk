# Design System: XiaoDesk Desktop Studio

Extracted from `C:\Users\frank\xiaodesk\src\desktop_app\static\styles.css`, `index.html`, `app.js`, and `app_shell.py`.

## 1. Visual Theme & Atmosphere

A restrained, light-mode desktop studio built for local PC automation, browser supervision, and memory inspection. Inspired by OpenBot, Linear, and Raycast restraint, the interface pairs a crisp Pure White (`#FFFFFF`) workspace and Soft Canvas (`#F7F7FA`) chrome with flat `1px` Lavender-Gray hairlines (`#E6E4EE`), zero external CDNs, tabular numerals, and a disciplined Deep Violet (`#6D28D9`) accent reserved strictly for primary calls to action, focus rings, active navigation indicators, and DAG connectors.

## 2. Color Palette & Roles

### Primary Foundation
- **Pure White (`#FFFFFF`)**: Primary card surfaces, topbar header, inputs, active sidebar pill, modals, and main workspace frame.
- **Soft Canvas (`#F7F7FA`)**: Application shell background, sidebar rail, table headers, preview stage backdrop, node headers, and inline mono pills. (Native WebView2 host window background: `#F8F7FC`.)
- **Surface Mist (`#F2F1F6`)**: Secondary recessed fills, inline `<code>` tags, bar chart tracks, and default status pills.
- **Surface Hover (`#EAE8F1`)**: Hover state for sidebar navigation items and soft neutral controls.
- **Soft Violet Tint (`#FAF8FF`)**: Subtle tinted surface for prompt/helper cards (`Instruksi xiaozhi.me`, Trace ID bar, running step cards).
- **Hairline Border (`#E6E4EE`)**: Default `1px` structural border for cards, sidebar divider, topbar, tables, and inputs.
- **Strong Border (`#D2CFE0`)**: Elevated border tone for workflow DAG nodes, dashed QR frames, and input hover states. (Subtle dot-grid & scrollbar neutral: `#DFDCE9`, `#D7D4E2`, `#B8B3C9`, `#CBC7D8`.)

### Accent & Interactive
- **Deep Violet (`#6D28D9`)**: Primary CTA fill, active sidebar left-rail indicator, active icon tint, dashed conditional edges, chart bar fills, and active tab text.
- **Violet Hover (`#5B21B6`)**: Hover state for primary buttons.
- **Electric Violet (`#7C3AED` / `#8B5CF6`)**: Workflow DAG arrowheads, default edge strokes, RAM line chart series, primary donut chart slice, and system tray fallback icon.
- **Lavender Glow (`#A78BFA`)**: Brand mark inner dot highlight and secondary donut chart slice.
- **Accent Soft (`#F3EFFE`)**: Focus ring wash (`2.5px`), active tab fill, pill button hover background, and countdown timer badge fill.
- **Accent Line (`#DDD4FE`)**: Border tone for tinted violet cards, active trace links, pill hover outlines, and timer badges.

### Typography & Text Hierarchy
- **Obsidian Ink (`#14121F`)**: Primary headings, active navigation labels, card titles, KPI values, brand mark fill, toast background, and active filter chip fill. (Donut total readout: `#1E1B4B`.)
- **Graphite Ink (`#4A465C`)**: Secondary body text, inactive nav items, field labels, soft button text, table values, and code blocks.
- **Muted Slate (`#7A758D`)**: Subtitles, uppercase micro-labels, metadata, timestamps, empty-state copy, and disabled-emphasis hints. (Neutral chart ticks / skipped step borders: `#6B7280`, `#9CA3AF`.)

### Functional States
- **Emerald Success (`#059669`)**: Connected indicators, completed step borders, and success text on **Emerald Wash (`#ECFDF5`)** with **Emerald Line (`#A7F3D0`)** (`#10B981` for CPU chart series and `#065F46` for banner text).
- **Amber Warning (`#92400E`)**: Pending/expiring states and remediation boxes (darkened for WCAG AA contrast on small text) on **Amber Wash (`#FFFBEB`)** with **Amber Line (`#FDE68A`)** (`#D97706` for pending nav dot).
- **Crimson Danger (`#DC2626`)**: Destructive buttons, emergency stop hover, failed step accents, and error toasts on **Crimson Wash (`#FEF2F2`)** with **Crimson Line (`#FECACA`)** (`#FCA5A5` hover border, `#991B1B` banner text, `#FFFCFC` error step card tint).
- **Data Visualization Palette**: `#7C3AED`, `#A78BFA`, `#10B981`, `#3B82F6`, `#F59E0B`, `#EC4899`, `#6366F1`, `#14B8A6`, `#F97316`, `#64748B`, `#0EA5E9` on `#F1EEF9` donut track and `#EAE7F2` gridlines.

## 3. Typography Rules

- **Sans Stack (`--font-sans`)**: `"Segoe UI Variable Text", "Segoe UI", system-ui, -apple-system, sans-serif` — clean, crisp native grotesk for zero-latency desktop rendering.
- **Monospace Stack (`--font-mono`)**: `"Cascadia Mono", "Consolas", ui-monospace, monospace` — used with `font-variant-numeric: tabular-nums` for request IDs, RAM/disk stats, file metadata, timers, pairing codes, logs, and code blocks.
- **Type Scale**:
  - **Pairing Code Display**: `26px`, weight `700`, letter-spacing `3px` (mono).
  - **Storage KPI Value**: `18px`, weight `600`, letter-spacing `-0.025em`, `tabular-nums`.
  - **Topbar Page Title (`h1`)**: `15.5px`, weight `600`, letter-spacing `-0.02em`, line-height `1.2`.
  - **Brand Name**: `13.5px`, weight `700`, letter-spacing `-0.02em`, line-height `1.15`.
  - **Card Heading (`h2`)**: `13.5px`, weight `600`, letter-spacing `-0.015em`.
  - **Body / Nav Item / Section Heading (`h3`)**: `13px`, weight `400`–`600`, line-height `1.45` (`-0.01em` on `h3`).
  - **Buttons / Inputs / Table Cells / Subtitles (`h4`)**: `12px`–`12.5px`, weight `500`–`600`.
  - **Field Labels / Badges / Mono Pills / Meta**: `11px`–`11.5px`, weight `500`–`600`.
  - **Uppercase Group & KPI Labels**: `10px`–`10.5px`, weight `600`, `text-transform: uppercase`, letter-spacing `0.04em`–`0.06em`.

## 4. Component Stylings

- **Buttons**: Flat `6px` radius (`--radius-sm`), `1px` border, `500` weight, `whitespace-nowrap`, `0.5px` press offset. Primary: `#6D28D9` fill / `#FFFFFF` text (`#5B21B6` hover). Soft: `#FFFFFF` fill / `#4A465C` text / `#E6E4EE` border (`#F2F1F6` hover). Danger: `#FFFFFF` fill / `#DC2626` text / `#FECACA` border (`#FEF2F2` hover). Sizes: default `6px 12px`, `sm` `5px 10px`, `xs` `3px 8px`.
- **Cards & Status Strip**: Flat `#FFFFFF` fill, `1px solid #E6E4EE`, `9px` radius (`--radius`), `14px 16px` padding, zero resting drop shadows. Modals use `12px` radius (`--radius-lg`) with `0 8px 28px rgba(20,18,31,0.08)` float shadow over `rgba(20,18,31,0.36)` backdrop with `2px` blur. Dashboard KPIs sit inside one unified 4-cell horizontal hairline `.status-strip` instead of separate puffy cards.
- **Navigation Sidebar**: Fixed `222px` rail on `#F7F7FA` with `1px` right border. Grouped uppercase headers (`Utama`, `Operasional`, `Sistem`). Active item sits on `#FFFFFF` with a subtle `0 1px 2px` shadow, `#14121F` `600` text, Deep Violet icon tint, and a `2.5px` vertical left-edge `#6D28D9` bar. Footer houses tabular RAM/disk stats and an emergency stop button (`Esc 2× Stop Darurat`).
- **Inputs & Forms**: `#FFFFFF` background, `1px solid #E6E4EE`, `6px` radius, `6px 10px` padding (`5px 8px` for `sm`). Hover turns border `#D2CFE0`; focus sets `#6D28D9` border with a `2.5px` `#F3EFFE` glow ring. Checkboxes use `accent-color: #6D28D9` at `14x14px`.
- **Workflow DAG Nodes & Ports**: `224px`-wide `#FFFFFF` cards on an `18px × 18px` `#DFDCE9` dot grid with `#D2CFE0` border, `#F7F7FA` header, mono violet node tag, and `12px` circular input/output ports (`#6D28D9` ring/fill) connected by `#8B5CF6` Bézier edges (`5 4` dash for conditional edges).
- **Live Browser Preview Frame**: Full-width rounded stage (`height: clamp(290px, 42vh, 460px)`) so the 3-column bottom grid stays visible above the fold at `1320×820`, with `#F7F7FA` backdrop, `object-fit: contain` image framing, integrated space selector + URL bar above, mono metadata line below, and fixed `inset: 12px` expand mode.
- **Accessibility & Focus**: `2px solid #6D28D9` `:focus-visible` outlines across all interactive controls, `white-space: nowrap` on `.status-pill`, `aria-current="page"` on active nav items, `role="tablist"`/`role="tab"`/`aria-selected` on tab bars, `aria-live="polite"` armed state on emergency stop, and `role="img"` labels on charts.

## 5. Layout Principles

- **Shell & Dimensions**: Desktop-first native shell (`1320×820` default window, `960×640` minimum). Fixed `222px` sidebar + fluid main workspace with a `52px`-tall `#FFFFFF` topbar and scrollable `#F7F7FA` content area (`padding: 14px 20px 24px`).
- **Grid & Spacing**: Built on a compact `4px` / `6px` / `8px` desktop rhythm (`10px`–`12px` grid gaps, `6px` action gaps, `14px 16px` card padding).
  - **Dashboard**: Unified 4-column status strip (`1.45fr repeat(3, 1fr)`), full-width Hero Browser Preview card, and 3-column bottom grid (`1.15fr 1.05fr minmax(240px, 0.72fr)`).
  - **Automation**: Toolbar + pill palette above `1fr / 288px` canvas-and-inspector split.
  - **Other Views**: Balanced `2`-column grids (`.two-col`) and `4`-column storage KPI row (`.kpi-grid`).
- **Responsive Breakpoint**: At `max-width: 1080px` (covering the `960×640` minimum window), `.status-strip` collapses to `2×2`, `.kpi-grid` collapses to `2×2`, `.dash-bottom-grid`, `.auto-layout`, and `.two-col` collapse to `1` column (`.inspector` flows below `.canvas-wrap`), and `#btn-refresh-top` collapses to icon-only.

## 6. Design System Notes for Stitch Generation

- **Atmosphere keywords**: Anti-slop desktop studio, Linear/Raycast restraint, crisp `1px` hairlines, Pure White & Soft Canvas, tabular monospace telemetry, disciplined Deep Violet accents, flat resting surfaces, zero CDN bloat.
- **Canonical colors**: Pure White (`#FFFFFF`), Soft Canvas (`#F7F7FA`), Hairline Border (`#E6E4EE`), Obsidian Ink (`#14121F`), Graphite Ink (`#4A465C`), Muted Slate (`#7A758D`), Deep Violet (`#6D28D9`), Accent Soft (`#F3EFFE`), Emerald Success (`#059669`), Amber Warning (`#B45309`), Crimson Danger (`#DC2626`).
- **Component prompts**:
  - Build a desktop workspace with a fixed `222px` `#F7F7FA` sidebar featuring a `2.5px` `#6D28D9` left-rail active indicator, uppercase section labels, and a bottom resource telemetry footer above an outlined emergency-stop button.
  - Group top-level operational KPIs into a single hairline-divided 4-column `#FFFFFF` status strip (`1px solid #E6E4EE`, `9px` radius) with uppercase `10.5px` labels and tabular `13px` values instead of four shadowed cards.
  - Use a `224px` draggable DAG node card on an `18px` `#DFDCE9` dot grid with `#F7F7FA` header, mono `#6D28D9` tag pill, `12px` circular side ports, and `#8B5CF6` Bézier connectors paired with a `288px` right-hand inspector panel.
