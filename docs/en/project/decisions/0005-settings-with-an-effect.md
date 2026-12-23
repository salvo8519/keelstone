# 0005. Settings with an effect

Status: Proposed. Issue: #84.

## Context

The upstream templates declare settings that no code reads with some answers, or with any: the
temperature with Pydantic AI, a storage cap "not enforced yet", switches of Deep Agents tools
that the library always adds, request limits replaced by per-category rules. An operator who
changes such a variable sees nothing happen, or believes a control is in place that is not.

## Decision

A generated project offers a setting only when the code rendered with the same answers reads it.
A setting is wired when it has a clear meaning for an operator and a small, testable
implementation in the framework that renders it (`TIMEZONE` on every task queue, the
OpenTelemetry settings with Logfire, the thinking settings with Pydantic Deep). Otherwise it is
removed, or rendered only with the answers where it works, together with its lines in
`.env.example`, `ENV_VARS.md`, the configuration guide and the deployment manifests.

`tests/test_settings.py` of generated projects enforces the rule on every answer set of the
render matrix: a setting nothing reads (directly, or through a member of `Settings` that is
read) fails it, and so does a documented variable that is neither a setting nor read by the
Compose files or a named program.

## Temperature and reasoning models

`AI_TEMPERATURE` is rendered only with LangChain, LangGraph and Deep Agents, which pass it to
the model. With Pydantic AI and Pydantic Deep the model keeps its own temperature, and a turn
sets one only when its caller asks for it. Reasoning models refuse the parameter, and one
project serves several models (`AI_AVAILABLE_MODELS`), so a global temperature would break
those models, and a fallback per model would be a list to maintain against every provider.
Upstream avoids the fallback on purpose; Keelstone keeps that choice.

## Consequences

- Removing a setting breaks no answer file: a Copier answer that feeds a removed setting stays
  a valid answer, or is kept and given an effect (`timezone`).
- A new setting comes with the code that reads it, in the same change, or the test fails.
- Limits that are code (the rate-limit rules) are documented as code, not as variables.
