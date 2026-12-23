---
title: Ignition 2027
description: Generate a stack on the Ignition 2027 beta, and what does not work there yet.
---

# Ignition 2027

New stacks run Ignition 8.3. To run 2027, name the version:

```sh
ignition-stack create demo --arch basic --ignition-version 2027.2.0-beta4
```

The flag takes any image tag on the 8.3 or 2027 line. It also works with the wizard (leave out `--arch`) and with `--from-file`, where it replaces the version in the file.

:::caution

2027.2.0-beta4 is a prerelease. Use it for testing, not production. Inductive Automation says the beta can still change, and that existing licenses do not work with it.

:::

## What works

These were booted on 2027.2.0-beta4:

- the basic, scale-out, and hub-and-spoke architectures, including Edge spokes
- a redundant pair
- the seeded Postgres connection
- `--disable-builtin`

## What does not work yet

`create` stops with an error instead of generating a stack with missing modules.

| Feature | Why |
| --- | --- |
| `--iiot` | The catalog has no Cirrus Link MQTT modules built for 2027. |
| MCP module drop-in | 2027 has no MCP module. Its built-in Catalyst Agent module replaces it. |
| Modules added with `modules add` | Each needs a 2027 build. Builds for 8.3 do not load. |

MySQL stacks need the driver downloaded before the first start, as on 8.3. See [MySQL](../services/mysql.md#seeding).

From 2027, module compatibility follows the year: a module built for 2027.2 loads on later 2027 releases, but not on 8.3 or on an earlier 2027 release.

## Upgrading a stack

Generated stacks are meant to be recreated, so create a new one from the saved config:

```sh
ignition-stack create demo-2027 -f demo/.ignition-stack/config.json --ignition-version 2027.2.0-beta4
```

This does not copy gateway data. See the [upgrade guide](https://docs.inductiveautomation.com/docs/2027/getting-started/installing-and-upgrading/ignition-8-upgrade-guide/83to2027-upgrade-guide) before upgrading a gateway you want to keep.
