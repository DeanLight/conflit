# API Reference

## Public API

::: conflit
    options:
      members:
        - load
        - files_used
        - MemoryFile
        - show_yaml
        - pprint_python
        - Context
        - TrackedVar

## CLI

See the [CLI guide](cli.md) for an introduction. Reference:

::: conflit.cli
    options:
      members:
        - cli
        - load_cli_config
        - parse_dotted_overrides
        - format_schema_help

## Core implementation details

The full pipeline implementation lives in `conflit.config`:

::: conflit.config
    options:
      members:
        - load_namespaces
        - expand_sources
        - merge_yamls
        - merge_sourced
        - source_of
        - yaml_validate

## Context groups

See the [Context Groups guide](contextgroup.md) for an introduction. Reference:

::: conflit.contextgroup
    options:
      members:
        - Context
        - TrackedVar
