# Third-Party Notices & Open-Source Attribution

This repository's original source code is licensed under the **MIT License** (see [`LICENSE`](./LICENSE)).

## Bundled Data & Vendored Code

- **[BetterGenshinImpact](https://github.com/babalae/better-genshin-impact)** (GPL-3.0, see [`licenses/BetterGI.txt`](licenses/BetterGI.txt)): independent combat timing table in `assets/combat_avatar.json`, reformatted by `scripts/sync_bettergi_assets.py` from `BetterGenshinImpact/GameTask/AutoFight/Assets/combat_avatar.json`. External avatar models are optional.
- **[genshin-db](https://github.com/theBowja/genshin-db)** (MIT, see [`licenses/genshin-db.txt`](licenses/genshin-db.txt)): skill metadata summarized in `models/skills/`.
- **[Supervision ByteTrack](https://github.com/roboflow/supervision)** (MIT, see [`pojun/vendor/sv_bytetrack/LICENSE.md`](pojun/vendor/sv_bytetrack/LICENSE.md)): vendored NumPy/SciPy ByteTrack adapter in `pojun/vendor/sv_bytetrack/` extracted from `supervision==0.25.1` (`box_iou_batch` and core tracker; no detector or weights bundled).
- **[EnkaNetwork/API-docs](https://github.com/EnkaNetwork/API-docs)**: protocol definitions and pinned ID mappings (`avatars.json`, `relics.json`, `weapons.json`) referenced in `pojun/importers/showcase_good.py` and `pojun/importers/showcase_ids.json`.
- **[frzyc/genshin-optimizer](https://github.com/frzyc/genshin-optimizer)**: GOOD format conventions and pinned DM/character sheet references (`libs/gi/dm/src/dm` and `libs/gi/sheets/src/Characters`) recorded in `pojun/importers/showcase_ids.json` and `pojun/importers/record_talents.json`.
- **[LeiShi1313/genshin-good-exporter](https://github.com/LeiShi1313/genshin-good-exporter)**: offline character-detail to GOOD v3 conversion conventions and C3/C5 talent slot/limit tables referenced in `pojun/importers/record_good.py` and `pojun/importers/record_talents.json`.
- **Community Wiki & Theorycrafting Sources**: individual monster mechanics, stage data, and strategy entries reference [BWIKI ??](https://wiki.biligame.com/ys/) and [KeqingMains](https://keqingmains.com/) via per-record source links in `assets/wiki/`, `models/monsters/`, and `pojun/games/genshin_theater/`. All game titles, characters, and artwork belong to their respective owners.

## Optional Runtime & Reference Tools

- **[gcsim v2.52.1](https://github.com/genshinsim/gcsim/tree/v2.52.1)** ([upstream LICENSE](https://github.com/genshinsim/gcsim/blob/v2.52.1/LICENSE)): optional external CLI for offline rotation benchmarks, installed separately into ignored `tools/gcsim/`. See [`docs/gcsim-live.md`](docs/gcsim-live.md).
- **[GGScanner (`Anyrainel/GGScanner`)](https://github.com/Anyrainel/GGScanner/releases/tag/v2026.12.29)**: optional external inventory OCR scanner placed manually in `tools/ggscanner/`.
- **[Irminsul (`konkers/irminsul`)](https://github.com/konkers/irminsul)**: optional external GOOD.json packet-capture exporter launched via `pojun/importers/irminsul_bridge.py` (user-installed, not bundled).
- **[bettergi-scripts-list (`babalae/bettergi-scripts-list`)](https://github.com/babalae/bettergi-scripts-list)**: format reference for optional read-only scanning of user-owned BetterGI AutoFight scripts in `pojun/games/genshin_theater/strategy_reference.py`.

## Python Runtime & Dev Dependencies

Versions pinned in `requirements.txt` and `requirements-dev.txt`:

- **pillow** `13.0.0` (MIT-CMU / HPND)
- **numpy** `2.6.0` (BSD-3-Clause)
- **scipy** `1.18.1` (BSD-3-Clause)
- **opencv-python** `5.1.0.95` (Apache-2.0)
- **onnxruntime** `1.32.0` (MIT)
- **rapidocr-onnxruntime** `1.4.4` (Apache-2.0)
- **windows-capture** `2.0.1` (`sys_platform == "win32"`, MIT)
- **pytest** `>=8,<10` (dev dependency, MIT)

The packaged Windows executable also includes the Python runtime, Python package notices, and Microsoft Edge WebView2 SDK components (`python-embed/LICENSE.txt`, `python-embed/Lib/site-packages`, and `WebView2-LICENSE.txt` inside the extracted folder).

## Design References

- **Sudongzai (`neverclover/Sudongzai`) & MaaEnd (`MaaEnd/MaaEnd`)** (GNU AGPL-3.0): architectural inspiration only for sliding-window combat state stabilization, compact share-code timelines, and static aspect-ratio ONNX reshaping.
- **FlavioForci/GenshinMapOverlay**: architectural inspiration for Alt-to-click translucent zero-injection overlay ergonomics.
- **OpenCollectionReader (`Kwuasimoto/OpenCollectionReader`) & Inventory_Kamera (`rogerioth/Inventory_Kamera`)** (MIT): passive 1080p capture philosophy and GOOD JSON roster export compatibility.

## Local dictation

The Windows build includes [python-sounddevice](https://github.com/spatialaudio/python-sounddevice), [PortAudio](https://www.portaudio.com/), [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and [CTranslate2](https://github.com/OpenNMT/CTranslate2). Their licenses and dependency notices remain with the bundled distributions. The [Whisper Small model](https://huggingface.co/Systran/faster-whisper-small) is an optional separate download. No weights are embedded in the executable.
