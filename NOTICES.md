# Notices

Copyright (C) 2026 perpetuallynovice

The app itself is under the GNU Affero General Public License, version 3 (`LICENSE`).
These parts come from other people and keep their own licenses.

## Files that are part of this repository

| What | Files | From | License |
| --- | --- | --- | --- |
| Fraunces | `app/assets/fonts/fraunces-*.woff2` | [The Fraunces Project Authors](https://github.com/undercasetype/Fraunces) | SIL Open Font License 1.1, in `app/assets/fonts/Fraunces-OFL.txt` |
| Figtree | `app/assets/fonts/figtree-*.woff2` | [The Figtree Project Authors](https://github.com/erikdkennedy/figtree) | SIL Open Font License 1.1, in `app/assets/fonts/Figtree-OFL.txt` |
| Open Sans | `app/assets/fonts/open-sans-*.woff2` | [The Open Sans Project Authors](https://github.com/googlefonts/opensans) | SIL Open Font License 1.1, in `app/assets/fonts/OFL.txt` |
| Yeti, a Bootswatch theme | `app/assets/themes/yeti-5.3.6.min.css` | [Bootswatch 5.3.6](https://bootswatch.com), Copyright (c) 2013 Thomas Park | MIT, below. One change: the fonts are loaded from this repository, not from Google |
| Bootstrap, which the theme contains | the same file | [Bootstrap 5.3.6](https://getbootstrap.com), Copyright (c) 2011-2025 The Bootstrap Authors | MIT, below |
| The gear icon | `app/assets/icons/settings.svg` | [Feather](https://github.com/feathericons/feather), Copyright (c) 2013-2023 Cole Bemis | MIT, below. Changed: its lines are a little thinner |
| Country outlines | `tools/map_source/world_50m.json`, and `app/assets/map_outline.json` made from it | [Natural Earth](https://www.naturalearthdata.com), in the form [plotly.js](https://github.com/plotly/plotly.js) ships it, Copyright (c) 2016-2024 Plotly Technologies Inc. | Natural Earth is in the public domain; plotly.js is MIT, below |
| Spec Kit | `.specify/` (without `memory/constitution.md`) and `.claude/skills/speckit-*/` | [Spec Kit](https://github.com/github/spec-kit), Copyright GitHub, Inc. | MIT, below |

The other icons in `app/assets/icons/` were drawn for this app. Their shapes were compared
with Feather, Lucide, Bootstrap Icons and Tabler Icons, and none is a copy.

The logo and the icons in `app/assets/brand/`, and `app/assets/favicon.ico`, were drawn for
this app:

- Its letters are those of IM FELL Double Pica by Igino Marini, as outlines. The font itself
  is not in this repository. Its
  [license file](https://github.com/google/fonts/blob/main/ofl/imfelldoublepica/OFL.txt) is
  the SIL Open Font License 1.1, Copyright (c) 2010, Igino Marini.
- The G is inspired by an initial in Lucy Larcom's "Childhood Songs" (1875).

## Data the app asks for while it runs

- **Place names and their positions**: © [OpenStreetMap](https://www.openstreetmap.org/copyright)
  contributors, under the Open Database License, through Nominatim.
- **Exchange rates**: the reference rates of the European Central Bank, through
  [Frankfurter](https://frankfurter.dev).

## Packages

`requirements.txt` names the Python packages the app needs. They are not part of this
repository: `pip` downloads them, each with its own license.

## The MIT License

It holds for each part marked MIT above, with the copyright line given there.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
