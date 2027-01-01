"""Ephemeral simulated questions for an authorized book paragraph."""

from dataclasses import dataclass

from .question_drafts import BookEdition, QuestionDraftService


class SimulationUnavailable(RuntimeError):
    """The provider failed or returned invalid candidates. Retrying is safe."""


@dataclass(frozen=True)
class SimulatedQuestion:
    book_id: str
    edition_id: str
    version: str
    paragraph_id: str
    question: str
    reference_answer: str
    simulated: bool = True


async def generate_simulated_questions(book_id, edition, paragraph_id, provider, *, timeout=20):
    """Caller must first authorize the edition and select its trusted paragraph.

    Results are ephemeral and never published to the question or reading stores.
    """
    if (not isinstance(book_id, str) or not book_id.strip() or len(book_id) > 128
            or not isinstance(edition, BookEdition) or not isinstance(paragraph_id, str)
            or isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 60):
        raise ValueError("invalid simulation scope")
    selected = [p for p in edition.paragraphs if p.paragraph_id == paragraph_id]
    if len(selected) != 1 or len(selected[0].text) > 4000:
        raise ValueError("invalid simulation paragraph")
    scoped = BookEdition(edition.edition_id, edition.version, tuple(selected))
    try:
        drafts = await QuestionDraftService().generate_drafts(scoped, provider, timeout=timeout)
        if not 1 <= len(drafts) <= 5:
            raise ValueError("invalid candidate count")
        results = []
        seen = set()
        for draft in drafts:
            question = draft.question.strip()
            answer = draft.reference_answer.strip()
            if (draft.evidence_paragraph_id != paragraph_id or draft.insertion_paragraph_id != paragraph_id
                    or len(question) > 200 or len(answer) > 500 or question in seen):
                raise ValueError("invalid candidate")
            seen.add(question)
            results.append(SimulatedQuestion(book_id, edition.edition_id, edition.version, paragraph_id, question, answer))
        return tuple(results)
    except Exception:
        # Do not expose provider responses, credentials or source text in errors.
        raise SimulationUnavailable("模拟问法生成失败，请重试") from None
