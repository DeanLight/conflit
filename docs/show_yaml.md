# Showing YAML in notebooks

`show_yaml` shows a YAML file as written — comments, key order, tags and spacing kept —
so a docs notebook can show the file a reader is about to load.

```python
from conflit import show_yaml

show_yaml("examples/gpu_large.yaml")
```

In Jupyter the result renders as a highlighted `yaml` block captioned with the file's name.
Anywhere else its `str` is the file's text, so `print(show_yaml(...))` prints the file itself.

## Part of a file

`keys=` keeps only some top-level keys, in the file's order, each with the comment lines
directly above it. A notebook that walks through a file part by part shows one part per cell:

```python
show_yaml("examples/experiment.yaml", keys=["experiment"])
```

```yaml
# experiment.yaml: experiment
# Experiment-level metadata — added on top of the composed layers.
experiment:
  name: orion-v1-large
  seed: 42
  tags:
    - baseline
    - gpu-large
```

Parts are picked by key, not by line range, so the cell keeps showing the same part when the
file gains lines above it. An unknown key raises `KeyError` naming the keys the file has.

## Text and captions

Pass `text=` to show YAML that is not in a file, and `title=` to caption it:

```python
show_yaml(text="model:\n  num_layers: 12\n", title="The override layer")
```

## The loaded result

`show_loaded` shows what `load` returns for a file — composed, merged, `!append` and
`!override` applied — as YAML. Comments are gone, since `load` drops them. It takes `keys=`
and `title=` as `show_yaml` does, and passes `compose_key=` and `overrides=` to `load`.

```python
from conflit import show_loaded

show_loaded("examples/experiment.yaml", keys=["model", "features"])
```

```yaml
# experiment.yaml (loaded)
model:
  architecture: transformer
  num_layers: 12
  hidden_dim: 1024
  num_heads: 16
  dropout: 0.1
features:
- mixed_precision
- gradient_checkpointing
- distributed_training
- compile_model
- wandb_logging
```
