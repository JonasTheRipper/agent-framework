from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str


class AbstractSearchProvider(ABC):
    @abstractmethod
    def search(self, query: str, *, category: str = 'general') -> list[SearchResult]:
        raise NotImplementedError
