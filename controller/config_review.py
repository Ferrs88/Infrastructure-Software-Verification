import re

DIRECTIVES = {
    "SPECIFICATION",
    "INIT",
    "NEXT",
    "INVARIANT",
    "INVARIANTS",
    "PROPERTY",
    "PROPERTIES",
    "CONSTANT",
    "CONSTANTS",
    "CHECK_DEADLOCK",
    "CONSTRAINT",
    "CONSTRAINTS",
    "ACTION_CONSTRAINT",
    "ACTION_CONSTRAINTS",
    "SYMMETRY",
    "VIEW",
    "ALIAS",
    "POSTCONDITION",
}
SINGULAR = {
    "INVARIANTS": "INVARIANT",
    "PROPERTIES": "PROPERTY",
    "CONSTANTS": "CONSTANT",
    "CONSTRAINTS": "CONSTRAINT",
    "ACTION_CONSTRAINTS": "ACTION_CONSTRAINT",
}


def inspect_configuration(
    config_name, config_text, entry_name, model_text, verifier="tlc", simulation=False
):
    issues = []
    sections = {}
    model_definitions = set(
        re.findall(
            r"(?m)^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:\([^\n)]*\))?\s*==",
            model_text or "",
        )
    )
    model_extends = bool(re.search(r"(?m)^\s*EXTENDS\b", model_text or ""))
    current = None
    for line_no, original in enumerate((config_text or "").splitlines(), 1):
        line = re.split(r"\\\*", original, maxsplit=1)[0].strip()
        if not line:
            continue
        match = re.match(r"^([A-Z][A-Z_]*)\b(.*)$", line)
        if match and match.group(1) in DIRECTIVES:
            section = SINGULAR.get(match.group(1), match.group(1))
            sections.setdefault(section, [])
            remainder = match.group(2).strip()
            if remainder:
                sections[section].append(remainder)
            current = section
        else:
            if not current:
                issues.append(
                    {
                        "level": "warning",
                        "line": line_no,
                        "message": "Text before the first recognized directive",
                    }
                )
            else:
                sections[current].append(line)
    if not config_text:
        issues.append(
            {
                "level": "warning",
                "message": "No configuration file selected. Check the model's default configuration and operators.",
            }
        )
    else:
        spec = bool(sections.get("SPECIFICATION"))
        init = bool(sections.get("INIT"))
        next_action = bool(sections.get("NEXT"))
        if spec and (init or next_action):
            issues.append(
                {
                    "level": "error",
                    "message": "Use SPECIFICATION or INIT + NEXT, not both.",
                }
            )
        if not spec and not (init and next_action):
            issues.append(
                {
                    "level": "error",
                    "message": "A TLC configuration needs SPECIFICATION or both INIT and NEXT.",
                }
            )
        if "CHECK_DEADLOCK" in sections:
            value = " ".join(sections["CHECK_DEADLOCK"]).upper().strip()
            if value not in ("TRUE", "FALSE"):
                issues.append(
                    {
                        "level": "error",
                        "message": "CHECK_DEADLOCK must be TRUE or FALSE.",
                    }
                )
            if value == "FALSE":
                issues.append(
                    {
                        "level": "note",
                        "message": "Deadlock detection is disabled; confirm terminal states are intentional.",
                    }
                )
        if "PROPERTY" in sections and simulation:
            issues.append(
                {
                    "level": "warning",
                    "message": "Random simulation does not establish temporal/liveness properties for every behavior.",
                }
            )
        if not sections.get("INVARIANT") and not sections.get("PROPERTY"):
            issues.append(
                {
                    "level": "warning",
                    "message": "No INVARIANT or PROPERTY selected. TLC will still check behavior/deadlocks.",
                }
            )
    checks = []
    for kind, key in (("safety", "INVARIANT"), ("temporal", "PROPERTY")):
        for line in sections.get(key, []):
            for name in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", line):
                checks.append({"kind": kind, "name": name})
    for key in ("SPECIFICATION", "INIT", "NEXT"):
        for line in sections.get(key, []):
            name_match = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", line)
            if name_match:
                checks.append({"kind": "behavior", "name": name_match.group(1)})
    known = set()
    for check in checks:
        if (
            check["name"] not in known
            and model_text
            and check["name"] not in model_definitions
        ):
            issues.append(
                {
                    "level": "warning",
                    "message": check["name"]
                    + " is not defined directly in the selected module"
                    + (
                        " (it might be imported via EXTENDS)." if model_extends else "."
                    ),
                }
            )
        known.add(check["name"])
    if not model_text:
        issues.append(
            {
                "level": "note",
                "message": "Model contents unavailable. Referenced operators could not be cross-checked.",
            }
        )
    return {
        "config": {"name": config_name, "text": config_text or ""},
        "model": {"name": entry_name, "operators": sorted(model_definitions)},
        "directives": {key: value for key, value in sections.items()},
        "checks": checks,
        "issues": issues,
        "validity": (
            "errors_detected"
            if any(x["level"] == "error" for x in issues)
            else "static_review_only"
        ),
        "validated_by_verifier": False,
        "note": "This is a static review, not a TLC/Apalache parser or proof of correctness.",
    }
