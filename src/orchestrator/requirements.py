import hashlib
import json


def fingerprint(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def supplied_spec(text) -> dict | None:
    if not isinstance(text, str) or not text.lstrip().startswith("{"):
        return None
    try:
        candidate = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(candidate, dict) or not {"status", "questions"}.intersection(candidate):
        return None
    if "questions" not in candidate or "status" not in candidate:
        raise ValueError("Missing specification status or questions")
    if not questions(candidate):
        dependencies(0, candidate)
    return candidate


def required_text(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Missing required text")
    return value


def questions(output: dict) -> list[str]:
    values = output["questions"]
    if not isinstance(values, list):
        raise ValueError("Expected a list of questions")
    return [required_text(q) for q in values]


def dependencies(number: int, spec: dict) -> list[int]:
    if spec["status"] != "complete" or questions(spec):
        raise ValueError("Incomplete specification")
    for key in ("objective", "scope", "non_goals", "context", "constraints", "acceptance",
                "deliverables", "complexity", "validation"):
        required_text(spec[key])
    ids = spec["dependencies"]
    if not isinstance(ids, list) or any(type(i) is not int or i <= 0 or i == number for i in ids):
        raise ValueError("Invalid dependencies")
    return ids


def review(output: dict) -> tuple[str, list[dict]]:
    verdict = output["verdict"]
    if verdict not in ("satisfactory", "changes_requested"):
        raise ValueError("Invalid verdict")
    comments = []
    summary = [required_text(output["summary"])]
    if not isinstance(output["findings"], list):
        raise ValueError("Invalid findings")
    for finding in output["findings"]:
        body = "{}. {} Suggested change: {}".format(
            required_text(finding["severity"]), required_text(finding["explanation"]),
            required_text(finding["correction"]))
        if finding.get("path") is None and finding.get("line") is None:
            summary.append(body)
        else:
            if type(finding["line"]) is not int or finding["line"] < 1:
                raise ValueError("Invalid review line")
            comments.append({"path": required_text(finding["path"]), "line": finding["line"],
                             "side": "RIGHT", "body": body})
    if verdict == "changes_requested" and not output["findings"]:
        raise ValueError("Missing actionable findings")
    return "\n".join(summary), comments
