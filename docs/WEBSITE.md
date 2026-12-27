# Project website and GitHub Pages

The GitHub Pages presentation source is isolated under `website/` (Jekyll
configuration, landing page, includes and site CSS). The canonical technical
documentation remains under `docs/`. The `Documentation site` workflow assembles
a temporary Jekyll source from `website/` plus the Markdown references and
shared illustration assets in `docs/`; it does not modify either source tree. The landing page presents four task cards: Clone, Create image, Restore image and Extract files from image. The fourth card uses `docs/assets/mockups/image-extraction.svg` for its read-only browser/extraction illustration.

## Project URL

The selected project URL is
[`https://q2dg.github.io/feclora/`](https://q2dg.github.io/feclora/).
This is the standard GitHub Pages project-site URL for the source repository
`q2dg/feclora`.

The separate hostname `https://feclora.github.io/` would require a user or
organization account named `feclora` and a repository named
`feclora.github.io`; it is not needed for this project-site publication.

## Publication status

The repository includes a Jekyll landing page, responsive CSS and a GitHub
Actions deployment workflow. The workflow uses the GitHub Pages Actions
deployment method and does not require a dedicated publishing branch.

GitHub Pages is now enabled for this repository with **GitHub Actions** as the
source. Pushes to `main` that change `website/`, `docs/` or the Pages workflow trigger
a deployment.
The site is considered published only after the workflow completes successfully
and the public URL responds with the landing page; publication can take several
minutes after the deployment job succeeds.

## Documentation integrity checks

Before Jekyll builds the site, the Pages workflow runs
`build/check_docs.py --check-external`. The general CI workflow runs the local
source-tree checks through `make -f build/Makefile validate`. The link validator scans both
`website/` and `docs/`, resolving website links to the canonical documentation
and shared illustration assets. The validator checks Markdown and
HTML links/assets, resolves Jekyll `.html` links to their Markdown source pages,
validates local heading anchors, and requires each operator-guide card to
include an illustration, descriptive alternative text and a destination link.

The Pages-only external-link pass probes HTTP(S) references. Confirmed HTTP
404/410 responses fail the build; transient network errors, rate limits and
provider-side blocking are reported as inconclusive warnings rather than
mistaken for missing pages. The project's own Pages URLs are excluded from this
pre-deployment pass because they may still serve the previous revision. After
deployment, the workflow requests every Markdown documentation page at its
published `.html` route (and the landing page) and fails if any is unavailable. This is a route
smoke test, not a substitute for browser review of every rendered page.
