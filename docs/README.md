# Documentation site

A static, multi-page website for Raspberry Pi MQTT Monitor: plain HTML, one CSS file and one small
script. There is no build step and nothing to install. The project `README.md` summarises these pages and links to sections in them, so keep the
heading `id`s when editing. The changelog page is derived from `CHANGELOG.md`.

## Preview locally

```bash
python3 -m http.server -d docs 8000
# then open http://localhost:8000/
```

## Publish with GitHub Pages

In the repo **Settings → Pages**, set **Source** to *Deploy from a branch*, choose the `master`
branch and the **`/docs`** folder. The site is served from the root of `/docs` (so `index.html`
is the home page and images resolve from `docs/images/`).

## Structure

- `index.html` — home (intro, features, links)
- `monitoring.html` — what gets monitored
- `installation.html` — automated and manual install, updating, uninstall
- `cli.html` — CLI reference
- `configuration.html` — config options, custom scripts, display backends, iperf3
- `home-assistant.html` — HA integration
- `external-sensors.html` — external sensors
- `changelog.html` — release notes
- `assets/styles.css` — shared theme (light/dark) and layout; colours are variables at the top
- `assets/nav.js` — theme button, mobile menu, copy buttons, heading links, "On this page" list
- `assets/fonts/` — Atkinson Hyperlegible Next and Mono, with their licence (`OFL.txt`)
- `images/` — images used by the pages

## Editing

- The header, sidebar and footer are repeated in every page, so change them in all of them.
- Give each `h2` and `h3` an `id`. Headings with one get a link and appear under "On this page".
  In the changelog only the versions have one: `<h2 id="v1.5.5">v1.5.5 <time datetime="2026-12-29">2026-12-29</time></h2>`.
- Wrap tables in `<div class="table-wrap">` so that they scroll on phones.
- Every `<pre>` gets a copy button. Use `<pre class="output">` for program output, and
  `<span class="c"># …</span>` to dim a comment.
- In the metrics table, use `<td class="on">enabled</td>` or `<td class="off">disabled</td>`.
