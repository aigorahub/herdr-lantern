# Gemini catalog diagnostics

Lantern Desktop cannot start a Gemini seat or use Gemini as the helper chat.
A Gemini model used by a different harness, such as Antigravity, is a separate
route. The restriction applies to the Gemini CLI.

## Existing configurations

Run `sh bin/onboard show` from the Lantern checkout to read a saved default.
If it names Gemini, `sh bin/onboard doctor` reports the unsupported choice.
Lantern leaves the saved choice in place until you select a supported harness.
For example, to change the default to Codex, run `sh bin/onboard apply --kind codex`.
A request to save Gemini as the default, including `apply --keep` on an existing
Gemini setting, fails without replacing the configuration.

`bin/model-preflight gemini <id> [thinking-level]` exits with status 3 and
reports `available: false`, `launchable: false`, and `substitute: null` in JSON.
The refusal applies even if a local package recognizes the model. It says
nothing about your account's access or quota.

## Inspect the local package

`bin/model-route gemini list` compares the installed Gemini model constants
with Lantern's policy below. It requires no routing acknowledgement and sends
no model request. Set `LANTERN_GEMINI_PACKAGE_ROOT` to an installed
`@google/gemini-cli` package if discovery through the executable fails.

`bin/model-route gemini <exact-id> [thinking-level]` also checks the canonical
`gemini` executable and rejects aliases, retired IDs and missing package entries.
Gemini CLI can remap IDs or use fallbacks. The exact-ID diagnostic requires
`LANTERN_GEMINI_ACK_NATIVE_ROUTING=1` to acknowledge that limitation. An explicit
thinking level additionally requires a compatible managed launcher with
`LANTERN_GEMINI_EFFORT_BRIDGE=1`. That check calls `gemini --lantern-capabilities`.

The returned arguments describe the requested configuration. They cannot
verify the effective model or thinking level. Do not use them to bypass the
Desktop restriction with a direct tab or space launch.

## Bounded lifecycle policy, reviewed 2026-11-02

The policy covers the following twelve IDs. It is a conservative Cloud-compatible routing policy, not a universal catalog. New model names require a policy review even if they appear in the installed package.

| Exact ID | Routing policy | Documented thinking levels |
|---|---|---|
| `gemini-3.1-pro-preview` | Current preview; access unknown | low, medium, high |
| `gemini-3.8-flash` | Current GA; access unknown | low, medium, high |
| `gemini-3.5-flash` | Current GA; access unknown | minimal, low, medium, high |
| `gemini-3-flash-preview` | Current preview; access unknown | minimal, low, medium, high |
| `gemini-3.5-flash-lite` | Current GA; access unknown | minimal, low, medium, high |
| `gemini-3.1-flash-lite` | Current GA; access unknown | minimal, low, medium, high |
| `gemini-3-pro-preview` | Blocked: original shut down March 9; alias behavior is not portable | Not routed |
| `gemini-2.5-pro` | Blocked: Cloud retirement October 20 | Not routed |
| `gemini-2.5-flash` | Blocked: Cloud retirement October 20 | Not routed |
| `gemini-2.5-flash-lite` | Blocked: Cloud retirement October 20 | Not routed |
| `gemma-4-31b-it` | Blocked: Developer API ID documented; Cloud route unqualified | Not routed |
| `gemma-4-26b-a4b-it` | Blocked: Developer API ID documented; Cloud route unqualified | Not routed |

Sources: [Cloud lifecycle](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/model-versions), [Cloud thinking](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/thinking), [3 Pro shutdown](https://ai.google.dev/gemini-api/docs/models/gemini-3-pro-preview), [Gemma Developer API IDs](https://ai.google.dev/gemma/docs/core/gemma_on_gemini_api). Cloud retirement is not a claim about Developer API retirement. A separately qualified backend can add an explicit policy in a later change; unknown is never treated as validated.
