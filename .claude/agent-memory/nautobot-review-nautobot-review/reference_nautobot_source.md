---
name: local-nautobot-source-for-api-checks
description: Where to find an installed Nautobot 3.x source tree on this machine to verify imports/APIs during reviews (the golden-config poetry env has no nautobot installed)
metadata:
  type: reference
---

The golden-config poetry venv (`~/Library/Caches/pypoetry/virtualenvs/nautobot-golden-config-*`) does not contain an installed `nautobot` package, and the system python has none either.

Installed Nautobot 3.x sources that can be grepped read-only to verify APIs (e.g. `nautobot.apps.forms` exports, `BaseTable` column handling, `DynamicGroup.members`):
- `~/Library/Caches/pypoetry/virtualenvs/nautobot-ssot-cisot-*/lib/python3.12/site-packages/nautobot` (3.2.2)
- `~/Library/Caches/pypoetry/virtualenvs/nautobot-ssot-mongo-*/lib/python3.12/site-packages/nautobot` (3.2.7)

**How to apply:** golden-config's minimum is Nautobot 3.1.0, so a symbol present in 3.2.x is strong but not conclusive evidence it exists in 3.1.0; say so when relying on it.
