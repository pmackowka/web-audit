"""Renderuj raport HTML z report.json i opcjonalnego findings.json."""

import json
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

SEVERITIES = {"krytyczna": 0, "wysoka": 1, "średnia": 2, "niska": 3}

# Teksty ze strony i od audytora są danymi, więc wszystkie wyrażenia w HTML escapujemy.
ENV = Environment(loader=FileSystemLoader(Path(__file__).parent), autoescape=True,
                  trim_blocks=True, lstrip_blocks=True)


def render_report(out: Path, mask) -> None:
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    path = out / "findings.json"
    review = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if review is not None:
        findings = review.get("findings") or []
        for finding in findings:
            if finding.get("severity") not in SEVERITIES:
                raise ValueError(f"Nieznana waga znaleziska: {finding.get('severity')!r}")
        review["findings"] = sorted(findings, key=lambda finding: SEVERITIES[finding["severity"]])
    html = ENV.get_template("report.html.j2").render(r=report, review=review, mask=mask)
    (out / "report.html").write_text(html + "\n", encoding="utf-8")
