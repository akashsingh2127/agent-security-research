"""Common protocol and boundary guard for Stage 1 evaluators."""

from typing import Protocol, TypeVar
from security_engine.schemas import EvaluatorVerdict

ViewT = TypeVar("ViewT", contravariant=True)


class SecurityEvaluator(Protocol[ViewT]):
    """Protocol implemented by Evaluator Conditions A-D."""

    name: str

    def evaluate(self, view: ViewT) -> EvaluatorVerdict:
        """Evaluate the strictly scoped evidence view and return a binary verdict."""
        ...
