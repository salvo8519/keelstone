# Design decisions

A decision record states one design choice of Keelstone, the context that made it necessary,
the options considered, and its consequences. Records are numbered and never rewritten: a later
record supersedes an earlier one and says so.

| Record | Title | Status |
| --- | --- | --- |
| [0001](0001-data-model-0-2-0.md) | Data model of release 0.2.0 | Accepted |
| [0002](0002-agent-event-protocol.md) | Agent event protocol | Accepted |
| [0003](0003-threat-model-0-2-0.md) | Threat model of release 0.2.0 | Accepted |
| [0004](0004-backend-dependency-cutoff.md) | Backend versions of generated projects | Accepted |
| [0005](0005-settings-with-an-effect.md) | Settings with an effect | Proposed |
| [0006](0006-durable-agent-turns.md) | Durable agent turns | Proposed |

A record is proposed in a pull request and accepted when the maintainer merges it. The blocks
of the roadmap (`roadmap.md`) that depend on a record do not write code before it is accepted.
