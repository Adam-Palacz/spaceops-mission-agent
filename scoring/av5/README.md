# AV5 freezes

`rubric.json` is the AV5.1 scoring rubric. `rubric-sample.json` is the deterministic sample checked by tests. Human review applies later to free-text agent claims.

`model-freeze.json` records `qwen2.5-coder:7b` on local Ollama before any AV5.2 run. The freeze itself does not call the model. The official OPSSAT-AD test stays closed.

Hidden RD4.3 references stay in `scoring/historical_cases/hidden/`. These freeze files contain no hidden cause text.
