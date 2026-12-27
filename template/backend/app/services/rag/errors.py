"""Errors of the retrieval pipeline (Keelstone)."""

import logging

from app.core.exceptions import ExternalServiceError

logger = logging.getLogger(__name__)


class KnowledgeBaseMisconfiguredError(ExternalServiceError):
    """Keelstone (#121): the embedding configuration of the project cannot store or search the
    vectors of a knowledge base (a model of unknown dimension, a retired model, a model over the
    limit of the index, a collection of another dimension).

    It is the operator's error, not the user's: API users get one generic message (503), and the
    reason, with what to set, is in the log only (``misconfigured``).
    """

    message = "The knowledge base is not available until an administrator fixes its configuration"
    code = "KNOWLEDGE_BASE_MISCONFIGURED"


def misconfigured(reason: str) -> KnowledgeBaseMisconfiguredError:
    """The error to raise for ``reason``, which is logged: the ingestion and the API do not
    return it."""
    logger.error("Knowledge base misconfigured: %s", reason)
    return KnowledgeBaseMisconfiguredError()
