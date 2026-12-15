# Petstore example

`openapi.yaml` (plus `schemas/order.yaml`) exercises most of what the
generator supports. This Gradle project compiles the generated sources and
tests them against Spring's `MockRestServiceServer`:

| Config | Style | Package |
| ------ | ----- | ------- |
| `springclientgen.toml` | `RestClient` classes | `com.example.petstore.client` |
| `springclientgen-http.toml` | `@HttpExchange` interfaces | `com.example.petstore.http` |

```bash
springclientgen generate
springclientgen -c springclientgen-http.toml generate
gradle test                                                   # Spring Boot 4.2 / Kotlin 2.4
gradle test -PspringBootVersion=3.5.16 -PkotlinVersion=2.2.21  # Spring Boot 3.5 / Kotlin 2.2
```

The generated sources under `src/main/kotlin` are committed, so changes to
the generator show up as reviewable diffs. The tool's unit tests fail when
those sources are stale.

The HTTP-interface configuration prints three warnings on purpose:
`@HttpExchange` cannot express `deepObject` parameters or comma-joined
arrays.
