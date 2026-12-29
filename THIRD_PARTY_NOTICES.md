# Third-Party Notices & Open-Source Attribution

This repository's original source code is licensed under the **MIT License** (see [`LICENSE`](./LICENSE)).

## Data and bundled libraries

- [BetterGenshinImpact](https://github.com/babalae/better-genshin-impact) publishes the independent combat timing table in [combat_avatar.json](https://github.com/babalae/better-genshin-impact/blob/main/BetterGenshinImpact/GameTask/AutoFight/Assets/combat_avatar.json). The local JSON copy in assets/ is reformatted by scripts/sync_bettergi_assets.py and retains [GPL-3.0](licenses/BetterGI.txt). External avatar models are optional.
- [genshin-db](https://github.com/theBowja/genshin-db) supplies the skill metadata summarized in models/skills/ under the [MIT license](licenses/genshin-db.txt). Monster records include individual source links. All game titles, characters and artwork belong to their respective owners.
- The ByteTrack adapter includes [Supervision](https://github.com/roboflow/supervision) code with its [MIT notice](pojun/vendor/sv_bytetrack/LICENSE.md).
- The Windows package contains Python, Python dependencies with their own notices and Microsoft WebView2 components. See python-embed/LICENSE.txt, package metadata in python-embed/Lib/site-packages and WebView2-LICENSE.txt in the extracted directory.

## Design references

- **Sudongzai (`neverclover/Sudongzai`) & MaaEnd (`MaaEnd/MaaEnd`)** — GNU AGPL-3.0: architectural inspiration only for sliding-window combat state stabilization, compact share-code timelines, and static aspect-ratio ONNX reshaping.
- **FlavioForci/GenshinMapOverlay**: architectural inspiration for Alt-to-click translucent zero-injection overlay ergonomics.
- **OpenCollectionReader (`Kwuasimoto/OpenCollectionReader`) & Inventory_Kamera (`rogerioth/Inventory_Kamera`)** — MIT: passive 1080p capture philosophy and GOOD JSON roster export compatibility.

## Optional runtime tools

- [gcsim v2.52.1](https://github.com/genshinsim/gcsim/tree/v2.52.1) runs as an external CLI for offline rotation benchmarks. Its executable, derived data catalog and [upstream license](https://github.com/genshinsim/gcsim/blob/v2.52.1/LICENSE) are installed separately in the ignored `tools/gcsim/` directory. See [setup and limitations](docs/gcsim-live.md).
