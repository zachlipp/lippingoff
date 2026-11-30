# Lipping Off

Code for my personal blog. Written in markdown, rendered by quarto.

## Serving locally

`quarto preview _quarto` builds the site, runs it at https://localhost:4870, and watches for changes.

## Deploying

This site deploys using GitHub Actions and GitHub Pages.

## Languages besides markdown

- `.ejs` — Embedded JavaScript templates. Quarto renders listing pages through these (`_quarto/_cards.ejs`).
- `.js` — Plain browser JavaScript, e.g. the p5 sketch in `_quarto/notes/2024-05-31-sampling/sketch/`.
## Checks

`scripts/check.py` runs some static analyses before allowing the site to publish.

### Correct thumbnail size

`magick in.png -resize 1200x675! thumbnail.png && open thumbnail.png`

## Coding agents

`agent_docs/` contains documentation written by coding agents; agents should refer to these documents.
