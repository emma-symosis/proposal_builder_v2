"""The client's published clarifications (Q&A answers), as later steps use them.

Step 1 turns a Q&A log — a table or running text — into `qa_item` pieces. The outline step
assigns each answer to the sections it affects, and the writer of each section is given
those answers, because they often change the base RFP ("Any training is in person").
"""

from __future__ import annotations

from dataclasses import dataclass

from proposal_builder.models.rfp import IngestResult

# Below this many characters of Q&A, every section is simply given all of it.
SHARE_ALL_BELOW_CHARS = 8_000


@dataclass(frozen=True)
class Clarification:
    id: str  # "Q12" (or "Q12@D7" when several Q&A files number from 1)
    question: str
    answer: str
    date: str
    filename: str

    def line(self, limit: int = 0) -> str:
        q = self.question if not limit or len(self.question) <= limit else self.question[:limit].rstrip() + "…"
        when = f" (asked {self.date})" if self.date else ""
        return f"{self.id}{when}: Q: {q} → A: {self.answer}"


def clarifications(ingest: IngestResult | None) -> list[Clarification]:
    """Every Q&A answer, newest file last (the "newest wins" order)."""
    if ingest is None:
        return []
    docs = [d for d in sorted(ingest.documents, key=lambda d: d.order) if any(n.qa for n in d.nodes)]
    several = len(docs) > 1
    out: list[Clarification] = []
    for d in docs:
        for n in d.nodes:
            if n.qa is None:
                continue
            qid = f"Q{n.qa.number or len(out) + 1}" + (f"@{d.doc_id}" if several else "")
            question, answer = " ".join(n.qa.question.split()), " ".join(n.qa.answer.split())
            out.append(Clarification(qid, question, answer, n.qa.date or "", d.filename))
    return out


def total_chars(items: list[Clarification]) -> int:
    return sum(len(c.question) + len(c.answer) for c in items)
