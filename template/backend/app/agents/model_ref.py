"""The provider and the model a model name refers to (Keelstone).

A project generated with every provider names its models ``<provider>/<model>``:
``openai/gpt-5.5``, ``anthropic/claude-opus-4-7``, ``google/gemini-2.5-flash``,
``openrouter/anthropic/claude-opus-4-7``. Each agent framework builds its model
from the parts returned here, so all of them read a name the same way.
"""

from typing import Literal, NamedTuple

Provider = Literal["openai", "anthropic", "google", "openrouter"]

_PROVIDERS: dict[str, Provider] = {
    "openai": "openai",
    "anthropic": "anthropic",
    "google": "google",
    "openrouter": "openrouter",
}


class ModelRef(NamedTuple):
    """A provider and the model name that provider knows."""

    provider: Provider
    model: str


def parse_model_ref(name: str) -> ModelRef:
    """The provider and the model that ``name`` refers to.

    The prefix is matched in any case and removed; the model name keeps its own
    case (fine-tuned model ids are case-sensitive). Everything after the first
    slash is the model, so ``openrouter/anthropic/claude-opus-4-7`` is
    ``anthropic/claude-opus-4-7`` at OpenRouter. A name without a known prefix
    is routed by model family, for configurations written before the prefixes:
    ``claude-*`` to Anthropic, ``gemini*`` to Google, anything else to OpenAI.

    Raises:
        ValueError: The name has a provider prefix and no model.
    """
    prefix, slash, rest = name.partition("/")
    provider = _PROVIDERS.get(prefix.lower()) if slash else None
    if provider is not None:
        if not rest:
            raise ValueError(f"Model name {name!r} names a provider and no model")
        return ModelRef(provider, rest)
    lowered = name.lower()
    if lowered.startswith("claude/"):
        return ModelRef("anthropic", name[len("claude/") :])
    if lowered.startswith("claude-"):
        return ModelRef("anthropic", name)
    if lowered.startswith("gemini"):
        return ModelRef("google", name)
    return ModelRef("openai", name)
