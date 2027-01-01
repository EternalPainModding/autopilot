<!-- SPDX-License-Identifier: Apache-2.0 -->
# Third-party notices and provenance

Autopilot is licensed under Apache-2.0 (`LICENSE`). Product source files carry
`SPDX-License-Identifier: Apache-2.0`. No copyleft/AGPL code is included in the
shipped tree, and no legacy or third-party implementation code is imported or
copied.

## Runtime dependencies

Versions and SHA-256 hashes of published artifacts are locked in
`src/requirements.lock` (sources: the official Python Package Index project
metadata/artifact listings). Direct runtime dependencies are pinned in
`pyproject.toml`:

| Package | Version | License | Source | Used by |
|---------|---------|---------|--------|---------|
| PyYAML (`pyyaml`) | 6.0.4 | MIT | https://pypi.org/project/PyYAML/ | `tasks.yaml` v2 loading |
| textual | 8.2.8 | MIT | https://pypi.org/project/textual/ | terminal operator view |

Transitive runtime dependencies locked for reproducibility:

| Package | Version | License | Source |
|---------|---------|---------|--------|
| rich | 15.0.0 | MIT | https://pypi.org/project/rich/ |
| markdown-it-py | 4.4.0 | MIT | https://pypi.org/project/markdown-it-py/ |
| mdit-py-plugins | 0.8.0 | MIT | https://pypi.org/project/mdit-py-plugins/ |
| linkify-it-py | 2.2.3 | MIT | https://pypi.org/project/linkify-it-py/ |
| mdurl | 0.1.2 | MIT | https://pypi.org/project/mdurl/ |
| Pygments | 2.21.1 | BSD-2-Clause | https://pypi.org/project/Pygments/ |
| platformdirs | 4.16.0 | MIT | https://pypi.org/project/platformdirs/ |
| typing-extensions | 4.16.0 | PSF-2.0 | https://pypi.org/project/typing-extensions/ |

## Provenance rules

- Dependency updates change pinned versions in `pyproject.toml`, regenerate
  `src/requirements.lock` with fresh published SHA-256 hashes, and pass the
  release gate (`lockfile` step).
- Model profile settings in product configuration must carry a `source`
  attribution (vendor documentation > user reports > provider metadata >
  provider defaults); the loader rejects profiles without one.
- Generated/assisted code is reviewed for license compatibility and must not
  introduce copyleft or vendored third-party code without a notice here.
- Product names mentioned in documentation are used only to describe
  compatibility or concepts; no endorsement is implied.
