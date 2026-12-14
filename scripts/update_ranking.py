import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


MARKER = "<!-- typing-trainer-ranking:v1 -->"
SUBMISSION = re.compile(
    r"^<!-- typing-trainer-ranking:v1 -->\n"
    r"Name: ([^\r\n]{1,48})\n"
    r"Score: ([0-9]{1,6})\n"
    r"Strokes: ([0-9]{1,6})\n"
    r"Mistakes: ([0-9]{1,6})"
    r"(?:\nWPM: ([0-9]{1,6}(?:\.[0-9])?)"
    r"\nAccuracy: ([0-9]{1,3}(?:\.[0-9])?)"
    r"\nMaxStreak: ([0-9]{1,6})"
    r"\nCompleted: ([0-9]{1,4}))?$"
)


def parse_submission(event):
    issue = event["issue"]
    body = (issue.get("body") or "").strip()
    if not body.startswith(MARKER):
        return None

    match = SUBMISSION.fullmatch(body)
    if not match:
        raise ValueError("Invalid typing score submission format.")

    name = match.group(1).strip()
    name, score_text, strokes_text, mistakes_text, wpm_text, accuracy_text, streak_text, completed_text = match.groups()
    score, strokes, mistakes = map(int, (score_text, strokes_text, mistakes_text))
    issue_number = issue.get("number")
    created_at = issue.get("created_at")
    if (
        not name
        or len(name) > 12
        or any(ord(char) < 32 for char in name)
        or not isinstance(issue_number, int)
        or issue_number < 1
        or not isinstance(created_at, str)
        or strokes > 5000
        or mistakes > strokes
        or score != strokes - mistakes
        or (wpm_text is not None and float(wpm_text) > 500)
        or (accuracy_text is not None and float(accuracy_text) > 100)
        or (
            accuracy_text is not None
            and abs(
                float(accuracy_text)
                - (100 if strokes == 0 else (strokes - mistakes) * 100 / strokes)
            )
            > 0.11
        )
        or (streak_text is not None and int(streak_text) > strokes)
        or (completed_text is not None and int(completed_text) > strokes)
    ):
        raise ValueError("Typing score submission is outside allowed limits.")

    record = {
        "name": name,
        "score": score,
        "strokes": strokes,
        "mistakes": mistakes,
        "date": created_at,
        "issue": issue_number,
    }
    if wpm_text is not None and accuracy_text is not None:
        record.update(
            wpm=float(wpm_text),
            accuracy=float(accuracy_text),
            maxStreak=int(streak_text),
            completed=int(completed_text),
        )
    return record


def add_record(data, record):
    if data.get("version") != 1 or not isinstance(data.get("rankings"), list):
        raise ValueError("ranking.json has an unsupported format.")

    if any(entry.get("issue") == record["issue"] for entry in data["rankings"]):
        return False

    data["rankings"].append(record)
    data["rankings"].sort(
        key=lambda entry: (-entry["score"], entry["mistakes"], entry["date"])
    )
    data["rankings"] = data["rankings"][:10]
    data["updatedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return True


def write_local_file(record):
    ranking_path = Path(os.environ["RANKING_FILE"])
    data = json.loads(ranking_path.read_text(encoding="utf-8"))
    if not add_record(data, record):
        print(f"Issue #{record['issue']} is already in the ranking.")
        return

    temporary_path = ranking_path.with_suffix(f"{ranking_path.suffix}.tmp")
    temporary_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary_path.replace(ranking_path)


def request_github_api(url, token, method="GET", body=None):
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "typing-trainer-ranking",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def write_github_file(record):
    repository = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GITHUB_TOKEN"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Invalid GitHub repository name.")

    base_url = (
        "https://api.github.com/repos/"
        f"{urllib.parse.quote(repository, safe='/')}/contents/ranking.json"
    )
    for attempt in range(5):
        current = request_github_api(f"{base_url}?ref=main", token)
        data = json.loads(base64.b64decode(current["content"]))
        if not add_record(data, record):
            print(f"Issue #{record['issue']} is already in the ranking.")
            return

        payload = {
            "message": "Update typing ranking",
            "content": base64.b64encode(
                (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            ).decode("ascii"),
            "sha": current["sha"],
            "branch": "main",
        }
        try:
            request_github_api(base_url, token, method="PUT", body=payload)
            print(f"Added issue #{record['issue']} to ranking.json.")
            return
        except urllib.error.HTTPError as error:
            response_body = error.read().decode("utf-8", errors="replace")
            if error.code == 409 or (error.code == 422 and "sha" in response_body.lower()):
                if attempt < 4:
                    time.sleep(0.25 * (2**attempt))
                    continue
            raise RuntimeError(f"GitHub rejected the ranking update: {response_body}") from error

    raise RuntimeError("Could not update ranking.json after concurrent changes.")


def main():
    event_path = Path(os.environ["GITHUB_EVENT_PATH"])
    event = json.loads(event_path.read_text(encoding="utf-8"))
    record = parse_submission(event)
    if record is None:
        print("Not a typing score submission; nothing to do.")
        return

    if os.environ.get("RANKING_FILE"):
        write_local_file(record)
    else:
        write_github_file(record)


if __name__ == "__main__":
    main()
