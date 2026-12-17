import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.convert_md_quiz import parse_quiz_markdown, to_rows


def test_parses_four_level_heading_and_options():
    md = """#### Q1. Which messaging service enables an event-driven model?

- [ ] Service Bus
- [ ] Event Hub
- [x] Event Grid
- [ ] Notification Hub
"""
    q = parse_quiz_markdown(md)[0]
    assert q["qid"] == "Q1"
    assert q["question"] == ["Which messaging service enables an event-driven model?"]
    assert q["correct"] == ["Event Grid"]
    assert q["wrong"] == ["Service Bus", "Event Hub", "Notification Hub"]


def test_parses_three_level_heading():
    md = """### Q102. What is the first stage of the framework?

- [ ] Adopt the cloud.
- [x] Define your strategy.
- [ ] Make a plan.
"""
    q = parse_quiz_markdown(md)[0]
    assert q["qid"] == "Q102"
    assert q["correct"] == ["Define your strategy."]


def test_indented_ref_line_is_not_glued_onto_the_option():
    md = """#### Q101. What should you create?

- [ ] Azure virtual machines.
- [x] an Azure App Service and Azure SQL databases.
      [Ref](https://azurecharts.com/overview/?f=paas)
"""
    q = parse_quiz_markdown(md)[0]
    assert q["correct"] == ["an Azure App Service and Azure SQL databases."]
    assert any("azurecharts.com" in n for n in q["notes"])


def test_multi_line_question_body_is_joined():
    md = """#### Q100. You develop Azure solutions.

You must connect to a No-SQL database. Which code segment should you use?

- [ ] new Container(EndpointUri, PrimaryKey)
- [x] new CosmosClient(EndpointUri, PrimaryKey);
"""
    q = parse_quiz_markdown(md)[0]
    assert q["question"] == [
        "You develop Azure solutions.",
        "You must connect to a No-SQL database. Which code segment should you use?",
    ]


def test_multi_answer_questions_join_with_semicolon():
    md = """#### Q99. Which two options apply?

- [x] Option A
- [x] Option B
- [ ] Option C
- [ ] Option D
"""
    rows = to_rows(parse_quiz_markdown(md))
    assert rows[0]["definition"] == "Option A; Option B"
    assert rows[0]["distractors"] == "Option C|Option D"


def test_explanation_becomes_notes():
    md = """#### Q2. Which option should you choose?

- [x] Notification Hub
- [ ] Event Grid

**Explanation:** Notification Hubs are designed for push notifications.
"""
    rows = to_rows(parse_quiz_markdown(md))
    assert "push notifications" in rows[0]["notes"]


def test_question_with_no_correct_answer_is_skipped():
    md = """#### Q3. Broken question?

- [ ] Only wrong answers
"""
    assert to_rows(parse_quiz_markdown(md)) == []


def test_pipe_in_option_raises():
    md = """#### Q4. Which command?

- [x] cat file | grep foo
- [ ] cat file
"""
    with pytest.raises(ValueError, match="Q4"):
        to_rows(parse_quiz_markdown(md))
