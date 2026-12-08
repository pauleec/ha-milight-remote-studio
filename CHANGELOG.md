# Changelog — Mi-Light Visual Remote & Panel Studio (Home Assistant)

## [0.2.0] - 2026-12-08

### Fixed
- **Faceplate Rendering Crash (`v0.1.2` Regression Reported by Cocoa):** Normalized remote payloads (`_normalizeRemoteRecord` in JS + `_ensure_rem_hex` in Python) when ESP32 Hub `/api/remotes` returns `device_id` / `hex_id` without `hex`, and guarded all `.toUpperCase()` paths so physical & custom remotes always mount their interactive SVG faceplates cleanly.
- **Standalone Bilingual (`EN` / `简体中文`) Sync:** Linked Overview, Studio, and Remote Doctor directly to `mlrs_ui_lang_v1` so switching languages inside the panel translates all UI chrome, built-in areas, and role badges immediately without changing Home Assistant's system language.

### Added
- **Unified Single-Bar Hub & Lighting Overview Dashboard:** Collapsed legacy stacked toolbars into a single top navigation & telemetry bar, placing all Paired 2.4 GHz Bulb Zones above the fold and Custom Multi-Zone Groups underneath.
- **2D Polar Hue/Saturation Coin + Dual BRI & CCT Sliders:** Interactive 46px polar disc (`0–360°` RGB hue rim fading radially to `0%` pure white center) paired with dedicated Brightness (`0–100%`) and White CCT (`2700K–6500K`) sliders, diffused living-aura card glow, and micro-swatches (matching the ESP32 Hub `web2` dashboard).
- **Hub-Grade Color-Coded Peel-Back Remote Cards:** Semantic role framing (`Zone Master`, `Stencil on Real Hardware`, `Stencil on Virtual Base`, `Physical RF -> Smart Home`), live RF transmission border flash, and interactive `Peel` sliders to inspect bare capacitive touch plates beneath custom stencils directly on the landing page.
- **Built-In Remote Doctor & Pairing Cockpit (`🩺 3. Remote Doctor`):** Dual-faceplate Source/Target diagnostics with vertical roller navigation (`↑`/`↓`, wheel, swipe) and live RF translator strip.
