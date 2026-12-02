"""Plain data containers shared by every stage of the pipeline."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any


@dataclass
class Word:
    """One piece of recognised text with its position on the page image (pixels)."""
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    conf: float = 1.0  # 0..1; engines without confidence report 1.0

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def h(self) -> float:
        return self.y1 - self.y0


@dataclass
class PageOCR:
    """Everything one engine read on one page. This is the raw OCR record: never edited."""
    engine: str
    page: int
    width: int
    height: int
    words: list[Word] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Flag:
    """A reason a human should look at a value. Flags never change data by themselves."""
    field: str            # column name, or "row" / "report"
    reason: str
    severity: str = "review"   # "review" (uncertain) | "error" (rule broken) | "info"
    alternatives: dict[str, str] = field(default_factory=dict)  # engine -> what it read


@dataclass
class Record:
    """One table row after structure reconstruction."""
    page: int
    y0: float
    y1: float
    values: dict[str, str]                      # column -> text exactly as chosen
    raw: dict[str, dict[str, str]] = field(default_factory=dict)   # engine -> column -> text
    conf: dict[str, float] = field(default_factory=dict)           # column -> 0..1
    flags: list[Flag] = field(default_factory=list)
    corrections: list[dict[str, str]] = field(default_factory=list)  # audit trail

    def flag(self, field_: str, reason: str, severity: str = "review", **alts: str) -> None:
        for f in self.flags:
            if f.field == field_ and f.reason == reason:
                return
        self.flags.append(Flag(field_, reason, severity, dict(alts)))


@dataclass
class Report:
    """A logical table: one header, its rows (possibly over several pages), its printed totals."""
    source: str
    pages: list[int] = field(default_factory=list)
    meta: dict[str, str] = field(default_factory=dict)
    records: list[Record] = field(default_factory=list)
    totals: dict[str, str] = field(default_factory=dict)   # as printed on the document
    checks: dict[str, Any] = field(default_factory=dict)   # computed vs printed
    flags: list[Flag] = field(default_factory=list)
    unparsed: list[dict[str, Any]] = field(default_factory=list)  # lines we could not place


@dataclass
class LooseTable:
    """A page that matched no known document type: rows/columns by geometry only."""
    source: str
    page: int
    rows: list[list[str]] = field(default_factory=list)
    note: str = ""
