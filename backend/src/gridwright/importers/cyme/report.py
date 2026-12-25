"""Import report: aggregated, explainable data-quality findings produced while importing."""

from __future__ import annotations

from enum import StrEnum
from typing import ClassVar

from pydantic import BaseModel, Field


class IssueSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class ImportIssue(BaseModel):
    code: str
    severity: IssueSeverity
    message: str
    count: int = 0
    samples: list[str] = Field(default_factory=list)


class ImportReport(BaseModel):
    source: str
    counts: dict[str, int] = Field(default_factory=dict)
    issues: list[ImportIssue] = Field(default_factory=list)

    MAX_SAMPLES: ClassVar[int] = 10

    def add(self, code: str, severity: IssueSeverity, message: str, sample: str | None = None) -> None:
        """Record one occurrence; occurrences with the same code are aggregated."""
        issue = next((i for i in self.issues if i.code == code), None)
        if issue is None:
            issue = ImportIssue(code=code, severity=severity, message=message)
            self.issues.append(issue)
        issue.count += 1
        if sample is not None and len(issue.samples) < self.MAX_SAMPLES and sample not in issue.samples:
            issue.samples.append(sample)

    def issue(self, code: str) -> ImportIssue | None:
        return next((i for i in self.issues if i.code == code), None)

    @property
    def has_errors(self) -> bool:
        return any(i.severity is IssueSeverity.ERROR for i in self.issues)

    def to_text(self) -> str:
        lines = [f"Import report for {self.source}"]
        lines += [f"  {k}: {v}" for k, v in sorted(self.counts.items())]
        for i in sorted(self.issues, key=lambda x: (x.severity != IssueSeverity.ERROR, x.code)):
            lines.append(f"  [{i.severity.value}] {i.code} x{i.count}: {i.message}")
            if i.samples:
                lines.append(f"      e.g. {', '.join(i.samples[:5])}")
        return "\n".join(lines)
