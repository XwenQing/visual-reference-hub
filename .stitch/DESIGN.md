---
name: Reference Desk — Operational Manual Dual-Luminance Edition (参考图工作台 v0.18.0)
density: balanced-precision (5/10)
variance: structured-asymmetric (7/10)
motion: restrained-hardware (4/10)
version: 0.18.0
colors:
  chassis: '#1B1F26'
  chassis-hi: '#242934'
  chassis-lo: '#13161C'
  header-bar: '#1A1E26'
  surface: '#FFFFFF'
  surface-alt: '#F4F6F9'
  surface-well: '#E4E8EE'
  page: '#F2F4F8'
  midground: '#F7F9FC'
  on-surface: '#14171C'
  on-surface-variant: '#4B5563'
  hint: '#5E6775'
  outline: '#D5DAE1'
  outline-strong: '#B8C0CC'
  primary: '#ECD018'
  primary-hover: '#DEC110'
  on-primary: '#14171C'
  primary-container: '#FAF7E4'
  success: '#059669'
  warning: '#D97706'
  error: '#DC2626'
typography:
  display-md:
    fontFamily: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif
    fontSize: 30px
    fontWeight: '700'
    lineHeight: 36px
    letterSpacing: -0.04em
  headline-lg:
    fontFamily: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif
    fontSize: 26px
    fontWeight: '700'
    lineHeight: 34px
    letterSpacing: -0.03em
  title-bar:
    fontFamily: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif
    fontSize: 14px
    fontWeight: '700'
    lineHeight: 20px
    color: '#F8FAFC'
  body-base:
    fontFamily: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif
    fontSize: 14px
    fontWeight: '400'
    lineHeight: 22px
  mono-telemetry:
    fontFamily: "SF Mono", "JetBrains Mono", "Fira Code", ui-monospace, SFMono-Regular, Menlo, monospace
    fontSize: 11px
    fontWeight: '700'
    lineHeight: 16px
    letterSpacing: 0.06em
rounded:
  default: 2px
  chamfer-lg: 16px 45deg top-right clip-path
  chamfer-md: 12px 45deg top-right clip-path
  chamfer-sm: 8px 45deg top-right clip-path
spacing:
  unit: 4px
  gutter: 24px
  rail-width: 344px
---

# Design System: Reference Desk — Operational Manual Dual-Luminance Edition (`v0.18.0`)

## 1. Benchmark Lineage & Dual-Luminance Architecture
Synthesized directly from the three benchmark visual references (*Arknights: Endfield* `OPERATIONAL MANUAL` + `[Protocol Pass]` / `PERLICA`, and *Blue Archive* `Account Info` & loading grid) together with ByteDance Arco/Semi motion discipline:

- **Outer Chassis (Far Background Ground)**: Deep anodized slate-charcoal (`#1B1F26` → `#13161C`) layered with dual-scale architectural blueprints (`120px` major / `24px` minor), subtle topographic contour curves, triangle lattice motif, calibrated `+` crosshairs, `feTurbulence` micro-grain (`opacity: 0.03`), and radial vignette depth mask.
- **Top Command Navigation Bar (`.topbar`)**: Inline 3-column dark hardware header hosting the Signal Yellow `#ECD018` square emblem (`// REF-DESK`), centered 4-tab view switcher (`Eagle 合集`, `搜索结果`, `搜集记录`, `画师日更`) where active tabs fill with Signal Yellow `#ECD018` + `#14171C` text, and right-aligned runtime status pills. Collapses cleanly into a 2-row scrollable command bar below `1080px`.
- **Left Index & Composer Rail (`.brief-panel`, `344px`)**: Sticky midground rail (`#F7F9FC`) crowned by a flush dark `INDEX & COMPOSER | SYS-01` header bar, containing a live-filtered `#rail-collection-index` accordion (`#rail-index-filter`) above the compact reference search & collection task composer.
- **Bright Daylight Operational Stage (`.library-panel`)**: High-key cool studio board (`#F2F4F8` / `#FFFFFF`) with a 16px 45° chamfer floating above the dark chassis (`drop-shadow(0 18px 40px rgba(0,0,0,0.34))`), housing the 4-cell live backend **Workbench Telemetry Strip** (`#workbench-telemetry-strip`), `.collection-toolbar` quick filter & sort bar (`Cmd/Ctrl+K`, `1–4` view switching), unified `12px` dot-matrix cover/placeholder wells, `#visual-preference-strip`, `#visual-recommended-queries`, and the **Harvest & Evolution Observatory** (`#daily-evolution-observatory`).

## 2. Dark Header Strip Pattern (`OPERATIONAL MANUAL` / `Account Info`)
Every primary modular surface uses a compact `#1A1E26` dark header strip paired with a `7px` Signal Yellow `#ECD018` square pip on the left and tabular monospaced metrics on the right:
- Collection cards: `.collection-card-header` + `.collection-card-count` + child preview chips (`.collection-card-subpills` from `child_names`) + `.collection-view-pill` (`View ↗`) pinned to bottom baseline.
- Reference asset cards & Visual Search cards: `.card-head-strip` housing `.card-category` and `.card-star`; `#view-visual` cards feature `.visual-result-inspect` click-to-inspect lightbox triggers and tabular-nums `.visual-review-badge` status pills.
- **Pro Lightbox (`#detail-dialog`)**: Dark studio stage (`.detail-stage` + `.detail-lightbox-toolbar`) with `←` / `→` keyboard & button item stepping (`#detail-prev`, `#detail-next`, `#detail-counter`), `适应窗口` / `1:1 原图` zoom toggle (`#detail-zoom-toggle` + `.detail-image-wrap.is-zoom-1x1`), and `#detail-telemetry` resolution/ratio/source/score strip across Eagle collections, job records, and `#view-visual` results.
- Daily artist panels: `.daily-card h3`, compact `.daily-connection-bar`, 3-platform live auth strip (`Pixiv`, `微博`, `小红书 18060`), `#daily-preset-bar` one-click profiles, `#daily-collect-recommended-queries` evolved query chips, `#daily-collect-hints` actionable recovery prompts, and `.evo-subhead` with top-6 collapsed `#daily-evo-seeds` (`#daily-evo-seeds-toggle`).
- Telemetry strip: `.telemetry-cell` with `.telemetry-head` dark header and large tabular-nums value; WCAG AA `>=4.5:1` contrast enforced across `--muted` (`#4B5563`), `--hint` (`#5E6775`), lightbox telemetry, and review pills.

## 3. Motion, Performance & Contracts
- GPU-only `transform` / `opacity` transitions, ByteDance curve set (`cubic-bezier(0.34, 0.69, 0.1, 1)`), staggered `moduleEnter`, progress sheen, `content-visibility: auto`, and `@media (prefers-reduced-motion: reduce)` support.
- Asset cache-busting query string `?v=0.18.0` in `static/index.html` must stay synchronized with `VERSION = "0.18.0"` in `app.py`.
- Primary backend summary contract: `GET /api/workbench/summary` telemetry payload, `child_names` preview array in `GET /api/eagle/collections`, `xiaohongshu` 18060 status in `GET /api/art-collector/auth/status`, structured `platform_statuses` hints in `POST /api/art-collector/auto-run`, plus `recommended_queries` in `GET /api/art-collector/evolution/observatory` and `GET /api/evolution/preferences`.
