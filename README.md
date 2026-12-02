<div align="center">

# SphereDock Catalog

**Centralized catalog for ASAP-NX and SphereDock**

[![Catalog](https://img.shields.io/badge/Catalog-JSON-2E7D32?style=flat-square)](./spheredock_catalog.json)
[![Updates](https://img.shields.io/badge/Updates-Automated-2563EB?style=flat-square)](https://github.com/Yorunokyujitsu/ASAP-NX/actions/workflows/catalog.yml)

</div>

## Catalog overview

| Group | Items | Category |
| :--- | :--- | :--- |
| **ASAP** | MissionControl, sys-con, SaltyNX, nx-ovlloader, emuiibo | ASAP |
| **L4T** | Android TV, Android Tablet, Ubuntu Noble, Ubuntu Jammy, Ubuntu Bionic, Lakka | OS |
| **Firmware** | Horizon OS | OS |

The [ASAP Catalog workflow](https://github.com/Yorunokyujitsu/ASAP-NX/actions/workflows/catalog.yml) runs from the default branch and publishes changes only to `catalog`. Source code and build scripts remain independent.

## Catalog endpoint

```text
https://raw.githubusercontent.com/Yorunokyujitsu/ASAP-NX/refs/heads/catalog/spheredock_catalog.json
```
