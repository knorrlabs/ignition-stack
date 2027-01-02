---
title: Deploy with Stoker
description: Take a project from your local stack to a gateway on Kubernetes, and keep it in sync through Git with the Stoker operator.
---

# Deploy with Stoker

This guide takes work you did on a local stack and runs it on Kubernetes. Your edits go into Git, and the [Stoker operator](https://knorrlabs.github.io/stoker-operator/) syncs them from Git to the cluster gateways.

```mermaid
graph LR
  local["Local gateway"] -- "ignition-stack pull" --> files["services/"]
  files -- "git push" --> git[("Git repository")]
  git -- "Stoker" --> cluster["Gateway on Kubernetes"]
```

## Before you begin

You need:

- A project made with `ignition-stack create`, with its stack running.
- A Git repository that the cluster can reach.
- A Kubernetes cluster with [cert-manager and Stoker installed](https://knorrlabs.github.io/stoker-operator/installation).
- `kubectl` and `helm`.

## 1. Pull your edits out of the gateway

Projects and settings that you create in the Designer or the gateway web UI live in a Docker volume. Copy them into the project:

```sh
cd demo
ignition-stack pull
```

The command lists every file it added, changed or removed under `services/`. To see the list without writing anything, add `--dry-run`.

The gateway's version wins. A file you edited only in `services/` is overwritten, because the stack reads that directory once, on first boot. Commit first if you're not sure.

`pull` leaves out:

- Resources that Ignition creates itself, such as built-in icons and themes, until you edit them.
- Each gateway's own historian ID (Ignition 2027).
- The `default` user source and API keys. They are local credentials, and your local `admin` / `password` login must not reach another environment.
- The backup of a redundant pair, because it mirrors its master.

## 2. Generate the deployment files

```sh
ignition-stack stoker --repo https://github.com/acme/plant.git
```

`--repo` is the address the cluster uses to read the repository. If the project isn't at the root of the repository, add `--repo-path`. The [CLI reference](../reference/cli.md) lists the other options.

The command writes two things and sends nothing to a cluster:

| Path | Contents |
| --- | --- |
| `stoker/` | A GatewaySync, one Helm values file per gateway, a Secret, and a README with the commands for your project |
| `services/<gateway>/config/resources/prod/` | Config that only the cluster gateways load |

The Secret holds a new API key and a new admin password. Git ignores it and stores only their hashes, so keep a copy of `stoker/secrets/gateway-secrets.yaml`.

## 3. Deploy

Follow `stoker/README.md` in your project. It has you push the files, apply the Secret and the GatewaySync, and install each gateway with the [official Helm chart](https://charts.ia.io).

A private repository also needs credentials. Uncomment `auth` in `stoker/gatewaysync.yaml` and see [Git authentication](https://knorrlabs.github.io/stoker-operator/guides/git-authentication).

## 4. Ship the next change

```sh
ignition-stack pull
git add services
git commit -m "Add line 2"
git push
```

Stoker applies the commit to the running gateway without a restart.

## Upgrade Ignition

Each file in `stoker/values/` sets the Ignition image that your project was created with, because the Helm chart otherwise installs its own default version. To upgrade a cluster gateway, change `image.tag` there and run the `helm upgrade` command from `stoker/README.md` again. Upgrade your local stack to the same version first.

## Settings that differ on the cluster

The cluster gateways run in the `prod` [deployment mode](https://docs.inductiveautomation.com/docs/8.3/platform/gateway/web-interface/platform/gateway-deployment-modes), and your local stack runs in `dev`. A resource in the `prod` collection replaces the one with the same name in `core`.

For example, to point the cluster at another database, copy `core/ignition/database-connection/db/` to `prod/ignition/database-connection/db/` and change `connectURL` in the copy. `pull` never touches `prod`.

## What isn't deployed

Only gateways are deployed. `stoker/README.md` lists what your project leaves behind:

- **Databases, brokers and other services.** The gateways look for them under the same names as in your local stack, such as `db`. Run them in the same namespace, or override the connection in `prod`.
- **Third-party modules.** Stoker syncs config, not `.modl` files.
- **Redundancy.** The master is deployed alone. The Helm chart has [its own redundancy settings](https://charts.ia.io/docs/ignition-helm-chart/installation/redundancy).
- **Gateway Network security settings.** The local stack accepts plain connections without approval. The cluster gateways use Ignition's defaults.

:::warning Keep the repository private
Passwords in `config/resources` are encrypted with a key that every default Ignition install shares. Anyone who can read the repository can recover them. Replace the demo passwords before you go to production.
:::

## If something goes wrong

- **`stoker/` already exists.** Add `--force` to rewrite it. Your credentials and your edits in `prod` are kept.
- **You lost the Secret, or cloned the project on another machine.** Run `stoker` with `--force`. It creates new credentials, so commit the result and apply the new Secret.
- **`GATEWAYS` stays at `0/1 synced`.** See [Stoker troubleshooting](https://knorrlabs.github.io/stoker-operator/reference/troubleshooting).
