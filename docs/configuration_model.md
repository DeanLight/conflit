# Configuration Model

`conflit` processes configuration in three phases:

1. **Load + expand namespaces** via `_compose`
2. **Merge namespace/object pairs** using merge semantics
3. **Optional validation** into a Pydantic model

---

## `_compose` behavior

`_compose` is a list of entries resolved relative to the file that declares
them. Each entry is either a plain path string or a `{namespace: path}` mapping:

```yaml
_compose:
  - base.yaml                    # merged at root
  - hardware: hardware.yaml      # all keys land under hardware.*
  - infra.storage: db.yaml       # all keys land under infra.storage.*
```

An entry's path may be a glob. It composes every YAML file (`.yaml`, `.yml`)
it matches, in sorted order, so a later file lays over an earlier one. `**`
matches any depth of directories:

```yaml
_compose:
  - parts/**                     # every YAML file under parts/, at any depth
  - tools: tools/*.yaml          # the YAML files directly in tools/, under tools.*
```

A glob skips the file that declares it. A glob that matches no YAML file is
refused, as a path that is not a file is.

Resolution is depth-first and cycle-checked. Each loaded YAML contributes a
`(namespace, payload)` pair — namespace `"."` means root merge. The current
file's own keys are merged last, so it acts as the final override layer on top
of everything it composes.

Namespace routing is useful when a config file is written as a flat document
but you want it to live under a specific key in the merged result — for example,
composing a standalone `hardware.yaml` under `hardware` so it never collides
with model or training keys.

---

## Merge semantics

### Default behaviour: deep merge

When no tag is present, dicts are **recursively merged** — only the keys
present in the overlay are updated, sibling keys from earlier layers are
preserved. Scalars replace (merging a scalar is the same as replacing it).

```yaml
# base.yaml
training:
  optimizer: adamw
  batch_size: 32
  max_epochs: 20

# gpu_large.yaml — patches two keys; optimizer and max_epochs come from base
training:
  batch_size: 256
  max_epochs: 100
```

Result: `training: {optimizer: adamw, batch_size: 256, max_epochs: 100}`.

### `!override` — explicit replacement

Use `!override` when you want to **replace** an entire value — a nested dict,
a list, or a scalar — discarding whatever the earlier layers set:

```yaml
# gpu_large.yaml — throw away base logging config entirely
logging: !override
  level: warning
  log_every_n_steps: 200
```

`!override` works on mappings, sequences, and scalars.

### `!append` — list accumulation

Use `!append` when a list should **grow** across layers rather than be replaced.
A common pattern is a feature-flag list that base configs seed and environment
configs extend:

```yaml
# base.yaml
features:
  - mixed_precision

# gpu_large.yaml — extends, does not replace
features: !append
  - distributed_training
  - compile_model

# experiment.yaml — extends again
features: !append
  - wandb_logging
```

The final `features` list will be
`["mixed_precision", "distributed_training", "compile_model", "wandb_logging"]`
— order preserved, no duplicates removed (deduplication is left to the
application if needed).

### Legacy `_conflit` key

`_conflit` is still recognised for compatibility:

```yaml
training:
  _conflit: override
  batch_size: 256
```

Supported strategy values: `override`, `merge`, `append`.

---

## Validation

Pass `schema=YourModel` to `load()` with a Pydantic model to turn the merged dict
into a validated, typed object:

```python
from pathlib import Path
from pydantic import BaseModel
from conflit import load

class TrainingConfig(BaseModel):
    optimizer: str
    batch_size: int

class AppConfig(BaseModel):
    training: TrainingConfig

cfg = load(Path("experiment.yaml"), schema=AppConfig)
# cfg.training.batch_size → int, IDE-autocompleted, validated
```

If no model is provided, `load()` returns a plain `dict[str, Any]`.

Validation errors from Pydantic (missing required fields, wrong types, failed
validators) surface immediately rather than silently producing wrong runtime
behaviour — which is the main reason to reach for `schema=` in production code.

---

## A list of sources, and `MemoryFile`

`load()` also takes a list of sources, each a path or a `MemoryFile`. They
compose in order, as if one file listed them in its `_compose`: each later
source lays over the earlier ones, with the same deep merge, `!override` and
`!append`.

A `MemoryFile` is a YAML file held in memory, with a name. It is the way to
change one part of a config in a notebook or a test without writing a file:

```python
from pathlib import Path
from conflit import MemoryFile, load, show_yaml

override = MemoryFile("short_run.yaml", """
training:
  max_epochs: 1
features: !append
  - debug_logging
""")
show_yaml(override)
cfg = load([Path("experiment.yaml"), override], schema=AppConfig)
```

A `MemoryFile` may `_compose` files on disk. Its relative entries resolve
against `base_dir` (default: the working directory), as a file's resolve
against its own directory:

```python
top = MemoryFile("top.yaml", "_compose: [base.yaml]\nrun_name: quick\n", base_dir="examples")
```

An error names a `MemoryFile` by its name: a YAML syntax error, a bad
`_compose` entry, a value that cannot merge. Under `schema=`, the Pydantic
`ValidationError` carries a note per error that names the source that set the
key (`namespaces.task.syscals: set in short_run.yaml`).

---

## The files a load used

`files_used()` takes what `load()` takes and lists every file the load reads,
once each, in the order it reads them. Each file a `_compose` names comes
before the file that names it, and a glob gives each file it matches. A file on
disk is its resolved path, and a `MemoryFile` is its name:

```python
from conflit import files_used

for f in files_used([Path("experiment.yaml"), override]):
    print(f)
```

Use it to see what a config depends on. A setting that a new file adds through
`_compose` shows here, beside the files you already know.

---

## Programmatic overrides

The `overrides` parameter applies an additional dict on top of the composed
result before validation. This is useful for injecting environment variables,
CLI flags, or test fixtures without touching the YAML files:

```python
cfg = load(
    Path("experiment.yaml"),
    overrides={"training": {"max_epochs": 1}},
    schema=AppConfig,
)
```

`overrides` is merged using the same default deep-merge semantics.
