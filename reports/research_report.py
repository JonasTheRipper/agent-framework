from dataclasses import dataclass, asdict


@dataclass(frozen=True)
class ResearchExcerpt:
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class ResearchSource:
    source_id: str
    title: str
    url: str
    snippet: str
    retrieved_at: str
    access: str  # snippet or page
    excerpt: str = ''
    truncated: bool = False
    sections: tuple[ResearchExcerpt, ...] = ()


@dataclass(frozen=True)
class ResearchFinding:
    claim: str
    source_ids: tuple[str, ...]
    confidence: str


@dataclass(frozen=True)
class ResearchReport:
    question: str
    summary: str
    findings: tuple[ResearchFinding, ...]
    sources: tuple[ResearchSource, ...]
    limitations: tuple[str, ...]

    def to_dict(self):
        return asdict(self)
