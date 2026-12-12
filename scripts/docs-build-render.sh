#!/usr/bin/env bash
# Build the API reference and render the documentation site (docs/_build).
# The API reference is built only if docs/_quarto.yml has a quartodoc section,
# so a site without one still renders.
set -euo pipefail
cd "$(dirname "$0")/../docs"
if grep -q '^quartodoc:' _quarto.yml; then
  quartodoc build
  quartodoc interlinks
fi
quarto render
