<div align="center">

# SphereDock Catalog

**Centralized catalog for ASAP-NX and SphereDock**

[![Catalog](https://img.shields.io/badge/Catalog-JSON-2E7D32?style=flat-square)](./spheredock_catalog.json)
[![Updates](https://img.shields.io/badge/Updates-Automated-2563EB?style=flat-square)](https://github.com/Yorunokyujitsu/ASAP-NX/actions/workflows/catalog.yml)

</div>

## Catalog overview

The catalog provides curated software, firmware, operating system bundles, emulators, tools and games for Nintendo Switch through a single JSON endpoint.

| Group | Entries | Contents | SphereDock category |
| :--- | ---: | :--- | :--- |
| **CFW** | 2 | hekate, Atmosphere | CFW |
| **ASAP** | 15 | Curated ASAP-NX applications, overlays and system modules | ASAP |
| **L4T** | 6 | Android TV, Android Tablet, Ubuntu Noble, Ubuntu Jammy, Ubuntu Bionic, Lakka | OS |
| **Firmware** | 1 | Horizon OS | OS |
| **Emulators** | 58 | Standalone emulators and emulator frontends | Emulators |
| **RetroArch Cores** | 157 | Libretro cores for RetroArch | Cores |
| **Tools** | 251 | Homebrew utilities, applications, overlays and system modules | Tools |
| **Advanced** | 13 | Advanced system utilities and overlays | Advanced |
| **Games** | 187 | Native homebrew games, ports and game engines | Games |
| **Miscellaneous** | 0 | Reserved for uncategorized entries | Miscellaneous |
| **Total** | **690** | | |

Entry counts reflect the current catalog snapshot and may change over time. Some packages appear in more than one group. RetroArch cores are shown in SphereDock when RetroArch is installed, and empty categories are hidden.

## Automated updates

The [ASAP Catalog workflow](https://github.com/Yorunokyujitsu/ASAP-NX/actions/workflows/catalog.yml) runs from the default branch, checks out the `catalog` branch, and uses [`tools/catalog.py`](./tools/catalog.py) to refresh the catalog.

- CFW, ASAP, L4T and firmware metadata are checked on scheduled runs.
- RetroArch, RetroArch cores and general catalog entries are checked every six hours and on manual runs.
- Release assets, available checksums, installation paths and catalog icon references are validated before publishing applicable updates.
- Pinned external downloads remain subject to their individual update settings.

Catalog changes are published only to the `catalog` branch. SphereDock source code and build scripts remain independent.

## Catalog endpoint

```text
https://raw.githubusercontent.com/Yorunokyujitsu/ASAP-NX/refs/heads/catalog/spheredock_catalog.json
```
