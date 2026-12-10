# Txori Kantua v1.0.0

> DRAFT. The release gate rejects this file while it contains `_fill in_`.
> It is completed when the MVP is accepted, not before.

- **Delivery date:** 11/12/2026
- **Commit:** _fill in_ (the one the tag points to)
- **Acceptance:** _fill in_ (link to issue #31 and to `release/acceptance.yaml` at that commit)

## What it is

IoT station on a Raspberry Pi 5 that recognises bird songs **locally**,
records environmental conditions and shows them on a dashboard and on an
interactive LCD screen in ES/EU/EN. It neither stores nor transmits audio.

## Installation

Follow, in this order, [provisioning.md](../docs/provisioning.md),
[broker.md](../docs/broker.md) and [operations.md](../docs/operations.md).

_fill in_: exact verified versions (Raspberry Pi OS, Python, Mosquitto,
Grafana) and reference to `deploy/requirements-pi.lock`.

## Changes

_fill in_: list of MVP capabilities with the PR that introduced each one.

## Evidence

_fill in_: one link per acceptance gate (`release/acceptance.yaml`) and the
result of the automated tests on the tagged commit.

## Known limitations

_fill in_: everything that does not work, only works in simulation or was cut
according to [mvp-scope.md](../docs/mvp-scope.md). A limitation omitted here is
a release defect.

## Privacy

Audio is processed in memory and discarded. Only species, score, model
version, timestamps, logical station identifier and environmental readings are
persisted. The audit that backs this: _fill in_.
