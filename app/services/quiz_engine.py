import random
import re
from difflib import SequenceMatcher

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import settings
from app.models.card import Card, Deck
from app.models.progress import CardStat
from app.utils.text import normalize_text


def get_distractor_pool(db: Session, subject: str, exclude_card_id: int) -> list[Card]:
    """
    Return a pool of cards to use as MCQ distractors.

    Args:
        db (Session): SQLAlchemy session.
        subject (str): Subject to prefer for distractors.
        exclude_card_id (int): Primary key of the card being tested — excluded
            from the pool so the correct answer is never a distractor.

    Returns:
        list[Card]: Active cards suitable for use as distractors. At least 3
        are needed for MCQ; the caller samples 3 from the returned list.

    Notes:
        Tries same-subject pool first. If fewer than 3 same-subject cards
        are available, falls back to the global card pool across all subjects.
        This makes MCQ robust even for small decks.
    """
    same_subject = (
        db.query(Card)
        .join(Deck, Deck.id == Card.deck_id)
        .filter(
            Deck.subject == subject,
            Card.id != exclude_card_id,
            Card.is_active.is_(True),
        )
        .all()
    )
    if len(same_subject) >= 3:
        return same_subject
    return (
        db.query(Card)
        .filter(Card.id != exclude_card_id, Card.is_active.is_(True))
        .all()
    )


def resolve_authored_options(card: Card, pool_cards: list[Card]) -> list[str]:
    """
    Resolve up to three wrong-answer strings for a card's forward MCQ question.

    Args:
        card (Card): The card being tested. Its pipe-delimited 'distractors'
            field supplies the authored wrong answers.
        pool_cards (list[Card]): Fallback cards whose definitions top up the
            list when the card has fewer than three authored distractors.

    Returns:
        list[str]: At most three wrong-answer strings, authored ones first.

    Notes:
        Authored entries equal to the card's own definition are dropped before
        top-up, so a mis-authored row cannot put the correct answer on screen
        twice. Comparison uses normalize_text(), matching check_answer(), so
        casing and diacritics do not create duplicates. When more than three
        authored distractors survive, three are sampled at random. Callers
        should only use this for the word_to_meaning direction — authored
        distractors are wrong answers and are meaningless in reverse.
    """
    norm_correct = normalize_text(card.definition)
    options: list[str] = []
    seen: set[str] = {norm_correct}

    for raw in (card.distractors or "").split("|"):
        text = raw.strip()
        if not text:
            continue
        norm = normalize_text(text)
        if norm in seen:
            continue
        seen.add(norm)
        options.append(text)

    if len(options) > 3:
        options = random.sample(options, 3)

    for pool_card in pool_cards:
        if len(options) >= 3:
            break
        norm = normalize_text(pool_card.definition)
        if norm in seen:
            continue
        seen.add(norm)
        options.append(pool_card.definition)

    return options[:3]


def select_cards_for_test(db: Session, deck_id: int, count: int) -> list[Card]:
    """
    Select cards for a single-deck Test session.

    Args:
        db (Session): SQLAlchemy session.
        deck_id (int): Target deck primary key.
        count (int): Number of cards to return.

    Returns:
        list[Card]: Randomly shuffled active cards from the deck, capped at
        count. If the deck has fewer than count active cards, all are returned.
    """
    cards = (
        db.query(Card)
        .filter(Card.deck_id == deck_id, Card.is_active.is_(True))
        .all()
    )
    random.shuffle(cards)
    return cards[:count]


def select_cards_for_big_test(
    db: Session,
    count: int,
    subjects: list[str] | None = None,
    user_id: int = 1,
) -> list[Card]:
    """
    Select cards for a Total Recall session, weighted toward weakest cards.

    Args:
        db (Session): SQLAlchemy session.
        count (int): Number of cards to return.
        subjects (list[str] | None): Restrict to these subject names.
            None or empty list means all active subjects.

    Returns:
        list[Card]: Active cards ordered by weakness score DESC, then random.
        Cards never seen rank highest (NULL weakness → nulls_first).
    """
    subq = (
        db.query(
            CardStat.card_id.label("card_id"),
            (
                1.0
                - func.sum(CardStat.times_correct)
                / func.nullif(func.sum(CardStat.times_seen), 0)
            ).label("weakness_score"),
        )
        .filter(CardStat.user_id == user_id)
        .group_by(CardStat.card_id)
        .subquery()
    )
    query = (
        db.query(Card)
        .outerjoin(subq, Card.id == subq.c.card_id)
        .filter(Card.is_active.is_(True))
    )
    if subjects:
        eligible_ids = [
            row.id for row in
            db.query(Deck.id).filter(Deck.subject.in_(subjects)).all()
        ]
        if not eligible_ids:
            return []
        query = query.filter(Card.deck_id.in_(eligible_ids))
    return (
        query.order_by(subq.c.weakness_score.desc().nulls_first(), func.random())
        .limit(count)
        .all()
    )


def pick_direction(
    preference: str,
    card: Card,
    stats: list[CardStat] | None = None,
) -> str:
    """
    Resolve the actual quiz direction for one question.

    Args:
        preference (str): Session direction preference — one of
            '1_only', '2_only', '3_only', '4_only',
            '1_and_2', 'all_available', 'random'.
        card (Card): The card being tested. Used to check whether directions
            3 and 4 are available (requires non-empty native field).
        stats (list[CardStat] | None): Existing CardStat rows for this card.
            When provided, the weakest available direction is chosen instead
            of uniform random. Directions never attempted rank highest (1.0).

    Returns:
        str: One of 'word_to_meaning', 'meaning_to_word',
             'native_to_meaning', 'native_to_word'.

    Notes:
        Preferences 3_only and 4_only fall back to direction 1 and 2
        respectively when card.native is empty. Big Test always passes
        '1_and_2' so directions 3 and 4 are never used across languages.
        A card with authored distractors is always forward-only: authored
        distractors are wrong answers, so the reverse direction cannot use
        them. This overrides every preference, including an explicit 2_only.
    """
    if card.distractors:
        return "word_to_meaning"

    has_native = bool(card.native)

    if preference == "1_only":
        return "word_to_meaning"
    if preference == "2_only":
        return "meaning_to_word"
    if preference == "3_only":
        return "native_to_meaning" if has_native else "word_to_meaning"
    if preference == "4_only":
        return "native_to_word" if has_native else "meaning_to_word"

    if preference == "1_and_2":
        available = ["word_to_meaning", "meaning_to_word"]
    else:
        available = ["word_to_meaning", "meaning_to_word"]
        if has_native:
            available += ["native_to_meaning", "native_to_word"]

    if stats is not None:
        stat_map = {s.direction: s for s in stats}

        def _weakness(direction: str) -> float:
            if direction not in stat_map:
                return 1.0
            s = stat_map[direction]
            return 1.0 if s.times_seen == 0 else 1.0 - s.times_correct / s.times_seen

        return max(available, key=_weakness)

    return random.choice(available)


def build_mcq_question(
    card: Card, distractors: list[Card], direction: str, category: str = "language",
    template_forward: str | None = None, template_reverse: str | None = None,
) -> dict:
    """
    Build one MCQ question dict with shuffled options.

    Args:
        card (Card): The card being tested.
        distractors (list[Card]): Exactly 3 distractor cards from the pool.
        direction (str): One of the 4 resolved direction values.
        category (str): 'language' or 'general' — selects question phrasing.
            Language decks always use vocabulary/translation framing ("What
            does X mean?", "How do you say X?"). General decks use
            template_forward/template_reverse when the deck's AI-generated
            templates are available, falling back to neutral fact-recall
            framing ("What is X?", "What is the term for X?") otherwise.
        template_forward (str | None): Deck-level template for word_to_meaning,
            containing the literal placeholder '{term}'. General decks only.
        template_reverse (str | None): Deck-level template for meaning_to_word,
            containing the literal placeholder '{definition}'. General decks only.

    Returns:
        dict: Keys — type, card_id, direction, question, options (4 items),
        correct_answer, and native (included for direction 1 when present).

    Notes:
        Options are shuffled so the correct answer appears at a random position.
        Direction 1 attaches the native field to the response for display.
        When the card has authored distractors, the forward direction uses
        them (topped up from the pool if fewer than three) instead of pool
        definitions. Cards without them take the pool path unchanged.
    """
    if direction == "word_to_meaning":
        if category == "general" and template_forward:
            question = template_forward.replace("{term}", card.term).replace("{definition}", card.definition)
        elif category == "general":
            question = f"What is '{card.term}'?"
        else:
            question = f"What does '{card.term}' mean?"
        correct = card.definition
        if card.distractors:
            options = [correct] + resolve_authored_options(card, distractors)
        else:
            options = [correct] + [d.definition for d in distractors]
    elif direction == "meaning_to_word":
        if category == "general" and template_reverse:
            question = template_reverse.replace("{term}", card.term).replace("{definition}", card.definition)
        elif category == "general":
            question = f"What is the term for: '{card.definition}'?"
        else:
            question = f"How do you say '{card.definition}'?"
        correct = card.term
        options = [correct] + [d.term for d in distractors]
    elif direction == "native_to_meaning":
        question = f"What does '{card.native}' mean?"
        correct = card.definition
        options = [correct] + [d.definition for d in distractors]
    else:
        question = f"What is the reading of '{card.native}'?"
        correct = card.term
        options = [correct] + [d.term for d in distractors]

    random.shuffle(options)

    result: dict = {
        "type": "mcq",
        "card_id": card.id,
        "direction": direction,
        "question": question,
        "options": options,
        "correct_answer": correct,
    }
    if direction == "word_to_meaning" and card.native:
        result["native"] = card.native
    return result



def build_typing_question(
    card: Card, direction: str, category: str = "language",
    template_forward: str | None = None, template_reverse: str | None = None,
) -> dict:
    """
    Build one typing prompt dict.

    Args:
        card (Card): The card whose answer the user must type.
        direction (str): One of the 4 resolved direction values.
        category (str): 'language' or 'general' — selects question phrasing
            (see build_mcq_question for why).
        template_forward (str | None): Deck-level template for word_to_meaning
            (see build_mcq_question).
        template_reverse (str | None): Deck-level template for meaning_to_word
            (see build_mcq_question).

    Returns:
        dict: Keys — type, card_id, direction, question, correct_answer, and
        native (included for direction 1 when present, shown as reading hint).

    Notes:
        correct_answer is stored as-is; normalize_text() is applied at
        evaluation time inside check_answer().
    """
    if direction == "word_to_meaning":
        if category == "general" and template_forward:
            question = template_forward.replace("{term}", card.term).replace("{definition}", card.definition)
        elif category == "general":
            question = f"Type the definition of: {card.term}"
        else:
            question = f"Type the meaning of: {card.term}"
        correct = card.definition
    elif direction == "meaning_to_word":
        if category == "general" and template_reverse:
            question = template_reverse.replace("{term}", card.term).replace("{definition}", card.definition)
        elif category == "general":
            question = f"Type the term for: {card.definition}"
        else:
            question = f"Type the word for: {card.definition}"
        correct = card.term
    elif direction == "native_to_meaning":
        question = f"Type the meaning of: {card.native}"
        correct = card.definition
    else:
        question = f"Type the reading of: {card.native}"
        correct = card.term

    result: dict = {
        "type": "typing",
        "card_id": card.id,
        "direction": direction,
        "question": question,
        "correct_answer": correct,
    }
    if direction == "word_to_meaning" and card.native:
        result["native"] = card.native
    return result


def check_answer(user_answer: str, correct_answer: str, fuzzy: bool = False) -> bool:
    """
    Evaluate any answer with diacritics-insensitive, case-insensitive matching.

    Args:
        user_answer (str): Raw string from user input.
        correct_answer (str): Expected answer from the card.
        fuzzy (bool): If True, also accept difflib ratio >= TYPING_FUZZY_THRESHOLD.

    Returns:
        bool: True if the answer is accepted as correct.

    Notes:
        Both sides are normalize_text()-ed before comparison, which strips
        diacritics and lowercases. This means 'café' == 'cafe' and
        'nǐ hǎo' == 'ni hao'. Meanings containing '/' or '|' are split into
        individual synonyms — any matching part is accepted as correct.
        Fuzzy matching is applied per-part and is only used for typing mode.
    """
    norm_user = normalize_text(user_answer)
    norm_correct = normalize_text(correct_answer)

    if norm_user == norm_correct:
        return True

    parts = [normalize_text(p) for p in re.split(r'\s*[/|]\s*', correct_answer) if p.strip()]
    if len(parts) > 1 and any(norm_user == p for p in parts):
        return True

    if fuzzy:
        if any(SequenceMatcher(None, norm_user, p).ratio() >= settings.TYPING_FUZZY_THRESHOLD for p in parts):
            return True

    return False
