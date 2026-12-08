# Example: checkpoint-service

This example mirrors the entity layout of
[Scrumdapp/checkpoint-service](https://github.com/Scrumdapp/checkpoint-service)
and demonstrates the generated folder structure and YAML style:

```text
migrations/
├── V001__init.yaml
└── V002__create_sequences.yaml
```

The entities are Kotlin, use `jakarta.persistence`, Hibernate 6 sequences and
Spring's camel-case-to-underscore naming.

Regenerate from scratch (run from `tools/pgroll-generator`):

```bash
rm -rf examples/checkpoint-service/migrations
python -m pgrollgen generate -c examples/checkpoint-service/pgrollgen.toml
```

Expected output includes:

- `check_point`, `check_point_names`, `checkpoint_sessions`
- primary keys named `pk_<table>`
- `checkpoint_sessions_seq` and `check_point_seq` with `INCREMENT BY 50`
- `check_point_names_seq` with `INCREMENT BY 1` from `@SequenceGenerator`
- `check_point_names.checkpoint_names` as `text[]`
- a `check_point.checkpoint_session_id` foreign key

Subsequent `pgrollgen generate` runs replay the existing migration files in
`migrations/` to determine the current schema and emit only the delta.
