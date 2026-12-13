
import re

from dataclasses import dataclass, asdict


@dataclass(frozen=True)
class Finding:

    title: str
    severity: str
    description: str
    evidence: str
    recommendation: str
    verified: bool


@dataclass(frozen=True)
class CargoTestRun:

    status: str
    returncode: int | None

    passed: int | None
    failed: int | None
    ignored: int | None

    timed_out: bool
    output_limit_exceeded: bool

    error_output: str

    @classmethod
    def from_result(cls, result: dict):

        stdout = result.get("stdout", "")
        stderr = result.get("stderr", "")

        returncode = result.get("returncode")

        timed_out = result.get("timed_out", False)

        output_limit_exceeded = result.get(
            "output_limit_exceeded", False
        )

        matches = re.findall(
            r"^test result: (?:ok|FAILED)\. "
            r"(\d+) passed; "
            r"(\d+) failed; "
            r"(\d+) ignored;",
            stdout,
            flags=re.MULTILINE
        )

        passed = None
        failed = None
        ignored = None

        if matches:

            passed = sum(int(m[0]) for m in matches)
            failed = sum(int(m[1]) for m in matches)
            ignored = sum(int(m[2]) for m in matches)

        if (
            timed_out
            or output_limit_exceeded
            or returncode is None
        ):
            status = "inconclusive"

        elif returncode != 0:
            status = "failed"

        elif passed and failed == 0:
            status = "passed"

        else:
            status = "inconclusive"

        return cls(
            status=status,
            returncode=returncode,
            passed=passed,
            failed=failed,
            ignored=ignored,
            timed_out=timed_out,
            output_limit_exceeded=output_limit_exceeded,
            error_output=(
                (stdout + "\n" + stderr)[-4000:]
                if status != "passed"
                else ""
            )
        )


@dataclass(frozen=True)
class TestReport:

    project: str
    summary: str

    test_runs: tuple[CargoTestRun, ...]
    findings: tuple[Finding, ...]

    @property
    def status(self) -> str:

        if not self.test_runs:
            return "inconclusive"

        return self.test_runs[-1].status

    @property
    def latest_run(self) -> CargoTestRun | None:

        if not self.test_runs:
            return None

        return self.test_runs[-1]

    @property
    def verified_findings(self) -> tuple[Finding, ...]:

        return tuple(
            finding
            for finding in self.findings
            if finding.verified
        )

    def to_dict(self) -> dict:

        result = asdict(self)

        result["status"] = self.status

        return result
        
@dataclass(frozen=True)
class Finding:
    title: str
    severity: str
    description: str
    evidence: str
    recommendation: str
    verified: bool
    category: str = "unknown"