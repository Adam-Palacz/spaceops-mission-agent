# AV3 - Representative learned detectors

**Status:** In progress. AV3.1 is Done. AV3.2 is In progress: the OPSSAT-AD validation fold is scored and the official test partition stays closed.

**Goal:** Add a small set of learned detectors only where the baseline table leaves a measured gap.

## Outcomes

- At most an autoencoder, a sequence autoencoder, and one temporal convolutional or transformer model.
- A written selection note that can reject all three.

## Definition of done

- [ ] Every row on [BOARD.md](BOARD.md) is Done with the evidence its spec requires.
- [ ] Synthetic CI fixtures under `data/telemetry/` and `evals/fixtures/` are unchanged by historical or live data.
- [ ] No task is marked Done from this planning document.

## How to work

Read [the phase README](../README.md) and [the master roadmap](../../MASTER.md) before implementation.
