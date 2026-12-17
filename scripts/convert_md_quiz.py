import argparse
import csv
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_HEADING_RE = re.compile(r'^#{3,4}\s+(Q\d+)\.?\s*(.*)$')
_OPTION_RE  = re.compile(r'^-\s+\[([ x])\]\s+(.*)$')
_REF_RE     = re.compile(r'^\[Ref\]\(', re.IGNORECASE)

_TEMPLATE_FORWARD = "{term}"
_TEMPLATE_REVERSE = "Which question does this answer: {definition}?"


def parse_quiz_markdown(text: str) -> list[dict]:
    """
    Parse a checkbox-style markdown quiz into per-question dicts.

    Args:
        text (str): Full markdown document contents.

    Returns:
        list[dict]: One dict per question with keys 'qid' (str), 'question'
        (list[str] of body lines), 'correct' (list[str]), 'wrong' (list[str]),
        and 'notes' (list[str]).

    Notes:
        Accepts both '###' and '####' heading levels, which the source file
        mixes. Lines appearing before the first option are question body;
        lines after it are notes. Indented '[Ref](...)' continuation lines
        inside an answer bullet are routed to notes rather than being
        appended to the option text.
    """
    questions: list[dict] = []
    cur: dict | None = None

    for raw in text.splitlines():
        heading = _HEADING_RE.match(raw.strip())
        if heading:
            if cur:
                questions.append(cur)
            body = heading.group(2).strip()
            cur = {
                "qid": heading.group(1),
                "question": [body] if body else [],
                "correct": [],
                "wrong": [],
                "notes": [],
            }
            continue

        if cur is None:
            continue

        option = _OPTION_RE.match(raw.strip())
        if option:
            target = cur["correct"] if option.group(1) == "x" else cur["wrong"]
            target.append(option.group(2).strip())
            continue

        line = raw.strip()
        if not line:
            continue

        if _REF_RE.match(line):
            cur["notes"].append(line)
        elif cur["correct"] or cur["wrong"]:
            cur["notes"].append(line)
        else:
            cur["question"].append(line)

    if cur:
        questions.append(cur)
    return questions


def to_rows(questions: list[dict]) -> list[dict]:
    """
    Convert parsed questions into importer-format row dicts.

    Args:
        questions (list[dict]): Output of parse_quiz_markdown().

    Returns:
        list[dict]: Rows with keys 'term', 'definition', 'sentence', 'notes',
        'distractors'. Questions with no correct answer or no body are skipped.

    Raises:
        ValueError: If any option contains a '|', which would corrupt the
            pipe-delimited distractors column.

    Notes:
        Multiple correct answers are joined with '; ' into one definition,
        keeping the single-answer card model. Wrong answers are joined with
        '|' for the distractors column.
    """
    rows: list[dict] = []
    for q in questions:
        term = " ".join(q["question"]).strip()
        if not term or not q["correct"]:
            continue

        for option in q["correct"] + q["wrong"]:
            if "|" in option:
                raise ValueError(
                    f"{q['qid']}: option contains a '|', which the distractors "
                    f"column cannot represent: {option!r}"
                )

        rows.append({
            "term": term,
            "definition": "; ".join(q["correct"]),
            "sentence": "",
            "notes": " ".join(q["notes"]).strip(),
            "distractors": "|".join(q["wrong"]),
        })
    return rows


def write_csv(rows: list[dict], out_path: Path) -> None:
    """
    Write rows to a CSV in the importer's 7-column positional format.

    Args:
        rows (list[dict]): Output of to_rows().
        out_path (Path): Destination file. Overwritten if present.

    Returns:
        None.

    Notes:
        Prepends question-template comment lines so bulk_import reads them
        instead of calling the AI to generate templates. The 'native' and
        'ipa' columns are always empty for these decks.
    """
    with out_path.open("w", encoding="utf-8", newline="") as f:
        f.write(f"# question_template_forward: {_TEMPLATE_FORWARD}\n")
        f.write(f"# question_template_reverse: {_TEMPLATE_REVERSE}\n")
        writer = csv.writer(f)
        writer.writerow(
            ["term", "definition", "native", "sentence", "ipa", "notes", "distractors"]
        )
        for r in rows:
            writer.writerow([
                r["term"], r["definition"], "", r["sentence"], "",
                r["notes"], r["distractors"],
            ])


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert a checkbox-style markdown quiz into importer CSV format."
    )
    parser.add_argument("source", type=Path, help="Path to the .md quiz file")
    parser.add_argument("output", type=Path, help="Path to write the .csv file")
    args = parser.parse_args()

    questions = parse_quiz_markdown(args.source.read_text(encoding="utf-8"))
    rows = to_rows(questions)
    write_csv(rows, args.output)
    print(f"Parsed {len(questions)} questions, wrote {len(rows)} rows to {args.output}")


if __name__ == "__main__":
    main()
