# AGENTS.md — nix2office

Instructions for coding agents in this repository. User chat messages override
this file. The closest AGENTS.md to an edited file takes precedence.

## Project

Nix2office builds a lightweight NixOS system for weak office hardware. A machine
takes one of three roles. `office` is a full desktop, `hybrid` adds an RDP thin
client, and `thin` is a minimal RDP kiosk. The public flake lives in this repo.
Each real machine has a private deployment under `~/work/testoffice/*/.deployment`
with `machine.toml`, sops-nix secrets and age keys.

## Layout

- `flake.nix`, `modules/`, `home/`, `packages/`, `lib/`, `examples/` hold the public NixOS and Home Manager code.
- `scripts/nix2office/` holds the Python wizard, maintenance, probe, diagnose, measure and the shared terminal dashboard in `tui.py`.
- `tests/` holds Python unittest cases and Nix evaluation fixtures.
- `docs/` holds Bulgarian documentation. `roadmap-bg.md` tracks stage state.
- `.deployment/` is gitignored and per machine. It holds `machine.toml`, SOPS secrets, age keys and `known_hosts`.

## Build and test

Run the same checks as CI after any change.

```sh
nix flake check --no-write-lock-file --option builders ''
```

Run individual checks with these commands.

```sh
nix develop --option builders '' -c python3 -m unittest discover -s tests -v
nix fmt -- --check flake.nix modules/*.nix home/*.nix lib/*.nix packages/*.nix examples/*.nix
```

The apps are `nix run .#configure`, `.#install`, `.#maintain`, `.#diagnose` and
`.#measure`. Keep the quick checks above local with `--option builders ''` for
CI parity. For heavy builds (the NixOS system, `.#install`, or any build expected
to run long), route through the `nix-build-router` skill instead of forcing a
local build. It estimates cache coverage and build time, builds locally under a
threshold, and asks before using an ephemeral remote builder from
`nix-aws-build-infra`. Preserve the existing pins and the separate comma nixpkgs.

## Verify time-sensitive facts

The active model's training cutoff is uncertain. Check versions, options, APIs
and vendor docs live before relying on them. Use the `mcp_nixos` server for
nixpkgs packages and options, `web_search` for vendor docs, and SSH for live
machine state. NixOS 26.05 is supported until the end of 2026, so a 26.11
migration is upcoming. Change pins only as part of an explicit migration task.

## Language

Write user-facing documentation, UI strings and prose in Bulgarian. Keep
established technical terms. Agent instructions and code comments may be English.

## Secrets and deployments

Keep `.deployment/`, age keys, passwords and decrypted secrets out of Git and the
Nix store. Never echo secret values into tool output. The wizard sets user
passwords through sops-nix `hashedPasswordFile` with `neededForUsers = true`.
The test machines are experimental and their credentials are test-only.

## Remote work and activation

Reach test machines over SSH with the YubiKey through the `ssh-yubikey` skill.
Verify the host key and hostname before acting. Handle sudo passwords privately.
Activation, reboot and disk erasure require explicit admin confirmation, and the
previous generation stays available. Disk erasure needs the full
`/dev/disk/by-id/...` path typed back as confirmation.

## Tuning discipline

Follow facts, then measurement, then an explained choice, then confirmation.
Derive settings from detected facts such as PCI/USB IDs, CPUID family/model, RAM,
disk type and codec profiles through generic rules. Give unknown hardware an
honest verify action. Treat AI suggestions as advisory. Deterministic rules and
the real probe validate every choice. Keep before/after measurements for any
performance claim.

## Tool contract in Codex exec

In `exec`, call `text(...)` to surface results, because a bare trailing expression
is discarded. `apply_patch` opens with `*** Begin Patch` and closes with
`*** End Patch` on bare marker lines. Batch independent reads with
`Promise.allSettled`. Reach for `rg` first. Avoid shell command chaining.

## Resume state

Read `docs/roadmap-bg.md` for stage status, the memory registry and rollout
summaries for history, and the active branch or PR for in-flight work. Keep
checkout facts distinct from user-confirmed live tests.

## Useful skills

`nix-toolbox` gives reproducible checks and devShell parity. `nix-build-router`
routes heavy builds between local and the `nix-aws-build-infra` remote builders
with operator approval. `ssh-yubikey` handles remote access.
`project-evidence-context` resumes work with prior decisions.
