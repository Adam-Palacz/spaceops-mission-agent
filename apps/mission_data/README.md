# Mission Data (`apps/mission_data`)

Source-agnostic telemetry adapters, provenance validation, mission/channel registry, dataset/ground-truth isolation, minimal historical-data model egress controls, and dataset adapters for Phase 03 ([03-real-world-mission-data](../../roadmap/03-real-world-mission-data/README.md)).

## Modules

- **`provenance.py`** — `ProvenanceRecord` and `RESERVED_METADATA_KEYS` (`mission_id`, `dataset_id`, `license`, `sample_kind`, `segment_id`, `sampling`, `time_basis`). Enforces version/checksum presence and rejects local paths, `file://` URIs, and credentials in `source_url`.
- **`registry.py`** — `MissionRegistry` and `load_registry()` for the git-versioned [data/mission_registry/registry.json](../../data/mission_registry/registry.json). Fails closed on unregistered channels, duplicate mission/dataset/channel IDs, or undeclared dataset channels.
- **`adapter.py`** — `TelemetryAdapter` protocol and `SyntheticFixtureAdapter`. Pure mapping to `TelemetryEventV1` without network access or license acceptance.
- **`isolation.py`** — `(mission_id, dataset_id)` isolation, `InvestigationTelemetryView`, evaluator-only `GroundTruthStore` / `PredictionStore`, role tool allowlists, OPS-SAT product separation (`opssat-ad` vs `opssat-reentry-uhf`), and prompt-template label checks (RD1.3).
- **`egress.py`** — Default-deny historical public-data model egress evaluation, derived-summary restriction inheritance, redaction rules, strict loopback verification, and direct-call/local-only transport guards (RD1.3).
- **`opssat_ad.py`** — Offline `OPSSATADAdapter`, Zenodo MD5 manifest loader, and separated telemetry/ground-truth importer for OPSSAT-AD (`opssat-ad` and synthetic CI `opssat-ad-lookalike`, RD2.1).
- **`opssat_reentry.py`** — Offline re-entry column map (RD2.2). Real UHF rows stay unread until a license and file checksums are recorded. The synthetic lookalike is `opssat-reentry-uhf-lookalike` and it does not write ground truth.
- **`readonly_pass.py`** — RD2.3 channel-citation check. The lookalike query does not call a model. The licensed pass calls one through an injected loopback callback. Neither path is the phase-exit replay.
- **`esa_ad.py`** — RD3.1 streaming lookalike for three anonymized ESA-AD contexts, the RD3.2 annotation split, and the RD3.3 slice manifest. Real archives stay unread until checksums are pinned. Mission3 is outside the published benchmark unless the report prints an override.
- **`cited_sources.py`** — RD4.1 curated public citation registry. Accepted sources need a license. Excerpts are stored only when the record allows them.
- **`failure_modes.py`** — RD4.2 cited failure modes. Corrective action is operator text. A source that forbids excerpts stores no procedure.
- **`historical_cases.py`** — RD4.3 visible packets and scorer-only hidden references. Diagnosis scoring accepts a known cause on the synthetic cohort.
- **`smap_msl.py`** — RD4.4 license gate. The current decision is a waiver. Samples stay out of CI.
- **`experiments.py`** — AV1.1 experiment registry. The official OPSSAT-AD split is the published train flag. Label columns and test-segment statistics are rejected.
