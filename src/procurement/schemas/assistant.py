"""Grounded assistant: the question, the answer, and the provenance of both.

The answer is composed only from a context bundle that deterministic code built (counts, price
spreads, alerts, the attachment's own detection). ``trace`` names the provider/model/prompt version
that produced the text, or why no model was called, so an answer can never be mistaken for data.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ChatMode = Literal["ai", "deterministic"]
AiOutcome = Literal["accepted", "rejected", "unavailable", "not_configured"]
ChatSourceKind = Literal["alert", "count", "price_spread", "attachment"]

MAX_QUESTION_CHARS = 2000
MAX_ANSWER_CHARS = 4000


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ChatRequest(_Model):
    message: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)

    @field_validator("message")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        """Whitespace is not a question: refuse it instead of spending tokens on it."""
        text = " ".join(value.split())
        if not text:
            raise ValueError("the question is empty")
        return text


class AttachmentSummary(_Model):
    """What the uploaded file was read as. Preview only: importing stays a separate decision."""

    filename: str
    sha256: str
    doc_type: str
    confidence: float
    method: Literal["ai", "rules"]
    line_count: int
    estimated_total: str | None
    currency: str | None
    reasons: list[str]
    href: str = "/upload"


class ChatSource(_Model):
    """One stored row or figure the answer may rely on, with the page that proves it."""

    kind: ChatSourceKind
    label: str
    href: str | None = None


class ChatTrace(_Model):
    provider: str
    model: str
    prompt_version: str
    schema_version: str
    outcome: AiOutcome
    error: str | None = None


class ChatReply(_Model):
    answer: str = Field(max_length=MAX_ANSWER_CHARS)
    mode: ChatMode
    # False when no model was called, or when the model itself said it could not answer from
    # the stored records. The UI shows that instead of presenting a guess as an answer.
    grounded: bool
    notice: str | None = None
    sources: list[ChatSource] = Field(default_factory=list, max_length=20)
    attachment: AttachmentSummary | None = None
    trace: ChatTrace


class ChatModelAnswer(_Model):
    """The schema the model's JSON reply must match (CLAUDE.md §5: validated, never trusted)."""

    answer: str = Field(min_length=1, max_length=MAX_ANSWER_CHARS)
    grounded: bool
    cited: list[str] = Field(default_factory=list, max_length=20)
