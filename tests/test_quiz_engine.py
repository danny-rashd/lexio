import random
from dataclasses import dataclass, field

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models.card import Card, Deck
from app.models.progress import CardStat
from app.services.quiz_engine import (
    build_mcq_question,
    build_typing_question,
    check_answer,
    get_distractor_pool,
    pick_direction,
    select_cards_for_big_test,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

@dataclass
class FakeCard:
    id: int
    term: str
    definition: str
    native: str | None = None
    deck_id: int = 1
    distractors: str | None = None


@dataclass
class FakeStat:
    direction: str
    times_seen: int
    times_correct: int
    card_id: int = 1


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()
    engine.dispose()


def _make_deck(db, subject: str, topic: str = "basics") -> Deck:
    deck = Deck(category="language", subject=subject, topic=topic)
    db.add(deck)
    db.flush()
    return deck


def _make_card(db, deck: Deck, term: str, definition: str, native: str | None = None) -> Card:
    from app.services.importer import compute_idempotency_key
    card = Card(
        deck_id=deck.id,
        term=term,
        definition=definition,
        native=native,
        idempotency_key=compute_idempotency_key(deck.category, deck.subject, deck.topic, term),
    )
    db.add(card)
    db.flush()
    return card


# ── MCQ ───────────────────────────────────────────────────────────────────────

def test_mcq_has_exactly_4_options():
    card = FakeCard(1, "hola", "hello")
    distractors = [FakeCard(2, "gracias", "thank you"), FakeCard(3, "perro", "dog"), FakeCard(4, "casa", "house")]
    q = build_mcq_question(card, distractors, "word_to_meaning")
    assert len(q["options"]) == 4


def test_mcq_correct_answer_in_options():
    card = FakeCard(1, "hola", "hello")
    distractors = [FakeCard(2, "gracias", "thank you"), FakeCard(3, "perro", "dog"), FakeCard(4, "casa", "house")]
    q = build_mcq_question(card, distractors, "word_to_meaning")
    assert q["correct_answer"] in q["options"]


def test_mcq_distractors_from_same_subject(db_session):
    es = _make_deck(db_session, "spanish")
    ja = _make_deck(db_session, "japanese")
    card = _make_card(db_session, es, "hola", "hello")
    for w, m in [("gracias", "thank you"), ("perro", "dog"), ("casa", "house"), ("agua", "water")]:
        _make_card(db_session, es, w, m)
    _make_card(db_session, ja, "inu", "dog", "いぬ")
    db_session.commit()

    pool = get_distractor_pool(db_session, "spanish", card.id)
    assert all(c.deck_id == es.id for c in pool)


def test_distractor_pool_falls_back_to_global_when_same_subject_lt_3(db_session):
    es = _make_deck(db_session, "spanish")
    ja = _make_deck(db_session, "japanese")
    card = _make_card(db_session, es, "hola", "hello")
    _make_card(db_session, es, "gracias", "thank you")  # only 1 other same-subject card
    for w, m in [("inu", "dog"), ("neko", "cat"), ("mizu", "water")]:
        _make_card(db_session, ja, w, m)
    db_session.commit()

    pool = get_distractor_pool(db_session, "spanish", card.id)
    subjects = {c.deck.subject for c in pool}
    assert len(subjects) > 1


def test_mcq_cross_subject_fallback_does_not_crash(db_session):
    es = _make_deck(db_session, "spanish")
    ja = _make_deck(db_session, "japanese")
    card = _make_card(db_session, es, "hola", "hello")
    _make_card(db_session, es, "gracias", "thank you")
    for w, m in [("inu", "dog"), ("neko", "cat"), ("mizu", "water")]:
        _make_card(db_session, ja, w, m)
    db_session.commit()

    pool = get_distractor_pool(db_session, "spanish", card.id)
    distractors = random.sample(pool, min(3, len(pool)))
    q = build_mcq_question(card, distractors, "word_to_meaning")
    assert q["correct_answer"] in q["options"]


# ── check_answer ──────────────────────────────────────────────────────────────

def test_check_answer_exact_match():
    assert check_answer("hello", "hello") is True


def test_check_answer_diacritics_insensitive():
    assert check_answer("cafe", "café") is True
    assert check_answer("ni hao", "nǐ hǎo") is True


def test_check_answer_fuzzy_match():
    assert check_answer("helo", "hello", fuzzy=True) is True


def test_check_answer_fails_below_threshold():
    assert check_answer("completely wrong", "hello", fuzzy=True) is False


# ── pick_direction ────────────────────────────────────────────────────────────

def test_pick_direction_3_only_falls_back_to_1_without_native():
    card = FakeCard(1, "hola", "hello", native=None)
    assert pick_direction("3_only", card) == "word_to_meaning"


def test_pick_direction_4_only_falls_back_to_2_without_native():
    card = FakeCard(1, "hola", "hello", native=None)
    assert pick_direction("4_only", card) == "meaning_to_word"


def test_pick_direction_random_only_returns_valid_for_card_with_native():
    card = FakeCard(1, "konnichiwa", "hello", native="こんにちは")
    for _ in range(50):
        d = pick_direction("random", card)
        assert d in ("word_to_meaning", "meaning_to_word", "native_to_meaning", "native_to_word")


def test_pick_direction_random_excludes_native_directions_without_native():
    card = FakeCard(1, "hola", "hello", native=None)
    for _ in range(50):
        d = pick_direction("random", card)
        assert d in ("word_to_meaning", "meaning_to_word")


def test_pick_direction_with_stats_picks_weakest():
    card = FakeCard(1, "konnichiwa", "hello", native="こんにちは")
    stats = [
        FakeStat("word_to_meaning", times_seen=10, times_correct=9),
        FakeStat("meaning_to_word", times_seen=10, times_correct=2),
        FakeStat("native_to_meaning", times_seen=10, times_correct=8),
        FakeStat("native_to_word", times_seen=10, times_correct=7),
    ]
    assert pick_direction("all_available", card, stats) == "meaning_to_word"


def test_pick_direction_treats_never_attempted_as_max_weakness():
    card = FakeCard(1, "konnichiwa", "hello", native="こんにちは")
    stats = [
        FakeStat("word_to_meaning", times_seen=10, times_correct=5),
        FakeStat("meaning_to_word", times_seen=10, times_correct=5),
    ]
    d = pick_direction("all_available", card, stats)
    assert d in ("native_to_meaning", "native_to_word")


# ── Direction-specific question content ───────────────────────────────────────

def test_direction_3_shows_native_as_prompt():
    card = FakeCard(1, "konnichiwa", "hello", native="こんにちは")
    distractors = [FakeCard(2, "a", "goodbye"), FakeCard(3, "b", "thank you"), FakeCard(4, "c", "please")]
    q = build_mcq_question(card, distractors, "native_to_meaning")
    assert "こんにちは" in q["question"]
    assert "konnichiwa" not in q["question"]


def test_direction_4_shows_native_prompt_and_term_as_answer():
    card = FakeCard(1, "konnichiwa", "hello", native="こんにちは")
    distractors = [FakeCard(2, "arigatou", "ty"), FakeCard(3, "sayounara", "bye"), FakeCard(4, "hai", "yes")]
    q = build_mcq_question(card, distractors, "native_to_word")
    assert "こんにちは" in q["question"]
    assert q["correct_answer"] == "konnichiwa"


# ── Category-aware phrasing ─────────────────────────────────────────────────────

def test_mcq_word_to_meaning_uses_translation_phrasing_for_language():
    card = FakeCard(1, "hola", "hello")
    distractors = [FakeCard(2, "gracias", "thank you"), FakeCard(3, "perro", "dog"), FakeCard(4, "casa", "house")]
    q = build_mcq_question(card, distractors, "word_to_meaning", category="language")
    assert q["question"] == "What does 'hola' mean?"


def test_mcq_word_to_meaning_uses_neutral_phrasing_for_general():
    card = FakeCard(1, "Hesse", "Wiesbaden")
    distractors = [FakeCard(2, "Saxony", "Dresden"), FakeCard(3, "Bavaria", "Munich"), FakeCard(4, "Saarland", "Saarbrücken")]
    q = build_mcq_question(card, distractors, "word_to_meaning", category="general")
    assert q["question"] == "What is 'Hesse'?"
    assert "mean" not in q["question"].lower()


def test_typing_word_to_meaning_uses_neutral_phrasing_for_general():
    card = FakeCard(1, "Hesse", "Wiesbaden")
    q = build_typing_question(card, "word_to_meaning", category="general")
    assert q["question"] == "Type the definition of: Hesse"
    assert "meaning" not in q["question"].lower()


def test_mcq_meaning_to_word_uses_translation_phrasing_for_language():
    card = FakeCard(1, "hola", "hello")
    distractors = [FakeCard(2, "a", "goodbye"), FakeCard(3, "b", "thank you"), FakeCard(4, "c", "please")]
    q = build_mcq_question(card, distractors, "meaning_to_word", category="language")
    assert q["question"] == "How do you say 'hello'?"


def test_mcq_meaning_to_word_uses_neutral_phrasing_for_general():
    card = FakeCard(1, "Bavaria", "Munich")
    distractors = [FakeCard(2, "Saxony", "Dresden"), FakeCard(3, "Hesse", "Wiesbaden"), FakeCard(4, "Saarland", "Saarbrücken")]
    q = build_mcq_question(card, distractors, "meaning_to_word", category="general")
    assert q["question"] == "What is the term for: 'Munich'?"
    assert "How do you say" not in q["question"]


def test_typing_meaning_to_word_uses_neutral_phrasing_for_general():
    card = FakeCard(1, "Bavaria", "Munich")
    q = build_typing_question(card, "meaning_to_word", category="general")
    assert q["question"] == "Type the term for: Munich"
    assert "word" not in q["question"].lower()


def test_mcq_defaults_to_language_phrasing_when_category_omitted():
    card = FakeCard(1, "hola", "hello")
    distractors = [FakeCard(2, "a", "goodbye"), FakeCard(3, "b", "thank you"), FakeCard(4, "c", "please")]
    q = build_mcq_question(card, distractors, "meaning_to_word")
    assert q["question"] == "How do you say 'hello'?"


# ── Deck-level question templates ───────────────────────────────────────────────

def test_mcq_uses_forward_template_when_provided():
    card = FakeCard(1, "Hesse", "Wiesbaden")
    distractors = [FakeCard(2, "Bavaria", "Munich"), FakeCard(3, "Saxony", "Dresden"), FakeCard(4, "Saarland", "Saarbrücken")]
    q = build_mcq_question(
        card, distractors, "word_to_meaning", category="general",
        template_forward="What is the capital of {term}?",
    )
    assert q["question"] == "What is the capital of Hesse?"


def test_mcq_uses_reverse_template_when_provided():
    card = FakeCard(1, "Hesse", "Wiesbaden")
    distractors = [FakeCard(2, "Bavaria", "Munich"), FakeCard(3, "Saxony", "Dresden"), FakeCard(4, "Saarland", "Saarbrücken")]
    q = build_mcq_question(
        card, distractors, "meaning_to_word", category="general",
        template_reverse="Which German state has {definition} as its capital?",
    )
    assert q["question"] == "Which German state has Wiesbaden as its capital?"


def test_mcq_falls_back_to_generic_phrasing_when_template_missing():
    card = FakeCard(1, "Hesse", "Wiesbaden")
    distractors = [FakeCard(2, "Bavaria", "Munich"), FakeCard(3, "Saxony", "Dresden"), FakeCard(4, "Saarland", "Saarbrücken")]
    q = build_mcq_question(card, distractors, "word_to_meaning", category="general", template_forward=None)
    assert q["question"] == "What is 'Hesse'?"


def test_typing_uses_forward_template_when_provided():
    card = FakeCard(1, "Hesse", "Wiesbaden")
    q = build_typing_question(
        card, "word_to_meaning", category="general",
        template_forward="What is the capital of {term}?",
    )
    assert q["question"] == "What is the capital of Hesse?"


def test_typing_template_ignored_for_language_category():
    card = FakeCard(1, "hola", "hello")
    q = build_typing_question(
        card, "word_to_meaning", category="language",
        template_forward="What is the capital of {term}?",
    )
    assert q["question"] == "Type the meaning of: hola"


# ── Big Test ──────────────────────────────────────────────────────────────────

def test_big_test_selects_unseen_cards_first(db_session):
    es = _make_deck(db_session, "spanish")
    seen_card = _make_card(db_session, es, "hola", "hello")
    unseen_card = _make_card(db_session, es, "gracias", "thank you")
    db_session.commit()

    stat = CardStat(card_id=seen_card.id, direction="word_to_meaning", times_seen=5, times_correct=3)
    db_session.add(stat)
    db_session.commit()

    result = select_cards_for_big_test(db_session, count=2)
    assert result[0].id == unseen_card.id


def test_big_test_direction_locked_to_1_and_2():
    card = FakeCard(1, "konnichiwa", "hello", native="こんにちは")
    for _ in range(50):
        d = pick_direction("1_and_2", card)
        assert d in ("word_to_meaning", "meaning_to_word")


# ── Authored distractors ──────────────────────────────────────────────────────

def _pool(n: int = 3) -> list[FakeCard]:
    return [FakeCard(id=100 + i, term=f"pool{i}", definition=f"pool def {i}") for i in range(n)]


def test_authored_distractors_are_used_verbatim():
    card = FakeCard(
        id=1, term="Which service is event-driven?", definition="Event Grid",
        distractors="Service Bus|Event Hub|Notification Hub",
    )
    q = build_mcq_question(card, _pool(), "word_to_meaning", category="general")

    assert set(q["options"]) == {
        "Event Grid", "Service Bus", "Event Hub", "Notification Hub",
    }
    assert q["correct_answer"] == "Event Grid"


def test_authored_distractors_top_up_from_pool_when_fewer_than_three():
    card = FakeCard(id=1, term="Q", definition="Correct", distractors="Wrong A|Wrong B")
    q = build_mcq_question(card, _pool(), "word_to_meaning", category="general")

    assert len(q["options"]) == 4
    assert {"Correct", "Wrong A", "Wrong B"} <= set(q["options"])
    assert len([o for o in q["options"] if o.startswith("pool def")]) == 1


def test_authored_entry_matching_correct_answer_is_dropped_then_topped_up():
    card = FakeCard(id=1, term="Q", definition="Event Grid",
                    distractors="Event Grid|Service Bus|Event Hub")
    q = build_mcq_question(card, _pool(), "word_to_meaning", category="general")

    assert len(q["options"]) == 4
    assert q["options"].count("Event Grid") == 1
    assert {"Service Bus", "Event Hub"} <= set(q["options"])


def test_more_than_three_authored_distractors_are_sampled_to_three():
    card = FakeCard(id=1, term="Q", definition="Correct",
                    distractors="A|B|C|D|E")
    q = build_mcq_question(card, _pool(), "word_to_meaning", category="general")

    assert len(q["options"]) == 4
    assert "Correct" in q["options"]


def test_card_without_distractors_uses_pool_exactly_as_before():
    card = FakeCard(id=1, term="hola", definition="hello")
    pool = _pool()
    q = build_mcq_question(card, pool, "word_to_meaning")

    assert set(q["options"]) == {"hello", "pool def 0", "pool def 1", "pool def 2"}


def test_pick_direction_forces_forward_for_authored_distractors():
    card = FakeCard(id=1, term="Q", definition="A", distractors="X|Y|Z")

    assert pick_direction("2_only", card) == "word_to_meaning"
    assert pick_direction("random", card) == "word_to_meaning"
    assert pick_direction("all_available", card) == "word_to_meaning"


def test_pick_direction_unchanged_without_distractors():
    card = FakeCard(id=1, term="hola", definition="hello")

    assert pick_direction("2_only", card) == "meaning_to_word"
