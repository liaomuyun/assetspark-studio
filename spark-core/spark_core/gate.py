"""Synchronous, local validator dispatch and evidence-based gate reports."""
from dataclasses import asdict, dataclass, field
from time import perf_counter_ns
from typing import Any, Callable, Dict, List, Optional

from ._storage import json_bytes


@dataclass
class GateCheck:
    name: str
    status: str
    message: str = ""
    details: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.status not in ("PASS", "WARN", "FAIL"):
            raise ValueError(f"Invalid check status: {self.status}")


def summarize_checks(checks) -> str:
    statuses = {c.status if isinstance(c, GateCheck) else c["status"] for c in checks}
    if statuses - {"PASS", "WARN", "FAIL"}:
        raise ValueError("Unknown check status")
    if "FAIL" in statuses:
        return "BLOCKED"
    return "WARN" if "WARN" in statuses else "PASS"


@dataclass
class GateReport:
    checks: List[GateCheck] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    auto_fixable: bool = False
    auto_fixed: bool = False
    repair_plan: list = field(default_factory=list)
    repaired_asset: Optional[str] = None
    execution_mode: str = "local"

    def to_dict(self, asset_id="", validator="", elapsed_ms=0.0):
        body = asdict(self)
        status = summarize_checks(self.checks)
        counts = [c["status"] for c in body["checks"]]
        return dict(**body, ok=status != "BLOCKED", asset_id=asset_id, validator=validator,
                    gate_status=status, passed_count=counts.count("PASS"), warn_count=counts.count("WARN"),
                    failed_count=counts.count("FAIL"), total_count=len(counts), elapsed_ms=elapsed_ms)


class AssetValidatorRegistry:
    """Register named callables, optionally indexed by (domain, kind).

    A validator receives run() keyword arguments and returns a GateReport, a
    list of checks, or a dict of GateReport fields. Counts are always derived.
    """
    def __init__(self):
        self._validators = {}
        self._domains = {}

    def register(self, name: str, validator: Callable, *, domain=None, kind=None):
        if not name or name in self._validators or not callable(validator):
            raise ValueError(f"Expected a unique name and callable: {name!r}")
        self._validators[name] = validator
        self._domains[name] = (domain, kind)
        return validator

    def list_validators(self, domain=None, kind=None):
        return sorted(name for name, (d, k) in self._domains.items()
                      if (domain is None or d == domain) and (kind is None or k == kind))

    def run(self, validator_name, **kwargs) -> Dict[str, Any]:
        started = perf_counter_ns()
        asset_id = kwargs.get("asset_id", "")
        try:
            result = self._validators[validator_name](**kwargs)
            if isinstance(result, list):
                result = {"checks": result}
            if isinstance(result, GateReport):
                report = result
            else:
                if not isinstance(result, dict) or not isinstance(result.get("checks"), list):
                    raise ValueError("Validator must return measured checks")
                report = GateReport(**{k: v for k, v in result.items() if k in GateReport.__dataclass_fields__})
            data = report.to_dict(asset_id, validator_name)
            json_bytes(data)
        except Exception as exc:
            report = GateReport(checks=[GateCheck("validator_execution", "FAIL", f"{type(exc).__name__}: {exc}")])
            data = report.to_dict(asset_id, validator_name)
        data["elapsed_ms"] = (perf_counter_ns() - started) / 1_000_000
        return data
