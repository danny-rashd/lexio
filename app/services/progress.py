from datetime import date, datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models.card import Card, Deck
from app.models.progress import CardStat, StudyLog
from app.services.srs import DEFAULT_EASE, next_review


def upsert_card_stat(
    db: Session,
    user_id: int,
    card_id: int,
    direction: str,
    is_correct: bool,
    grade: str | None = None,
) -> None:
    """
    Increment seen/correct counts for a user+card+direction pair after an answer.
    When a flashcard grade is provided, also updates the SRS scheduling fields.

    Args:
        db (Session): SQLAlchemy session.
        user_id (int): ID of the user answering.
        card_id (int): Card that was just answered.
        direction (str): One of 'word_to_meaning', 'meaning_to_word',
            'native_to_meaning', 'native_to_word'.
        is_correct (bool): Whether the answer was accepted as correct.
        grade (str | None): Flashcard grade ('again','hard','good','easy').
            When provided, SM-2 is applied to update srs_* fields.

    Notes:
        Upserts on (user_id, card_id, direction). grade=None leaves SRS fields unchanged.
    """
    stat = (
        db.query(CardStat)
        .filter(
            CardStat.user_id == user_id,
            CardStat.card_id == card_id,
            CardStat.direction == direction,
        )
        .first()
    )
    now = datetime.now(timezone.utc)

    if stat:
        stat.times_seen += 1
        if is_correct:
            stat.times_correct += 1
        stat.last_seen_at = now
        if grade:
            new_int, new_ef, new_due, new_reps = next_review(
                grade, stat.srs_interval, stat.srs_ease_factor, stat.srs_repetitions
            )
            stat.srs_interval    = new_int
            stat.srs_ease_factor = new_ef
            stat.srs_due_date    = new_due
            stat.srs_repetitions = new_reps
    else:
        stat = CardStat(
            user_id=user_id,
            card_id=card_id,
            direction=direction,
            times_seen=1,
            times_correct=1 if is_correct else 0,
            last_seen_at=now,
        )
        if grade:
            new_int, new_ef, new_due, new_reps = next_review(grade, 1, DEFAULT_EASE, 0)
            stat.srs_interval    = new_int
            stat.srs_ease_factor = new_ef
            stat.srs_due_date    = new_due
            stat.srs_repetitions = new_reps
        db.add(stat)

    db.commit()


def get_weakest_cards(db: Session, user_id: int, limit: int = 20) -> list[dict]:
    """
    Return cards ranked by aggregated weakness score across all decks and directions
    for the given user.

    Args:
        db (Session): SQLAlchemy session.
        user_id (int): Filter stats to this user only.
        limit (int): Maximum number of cards to return.

    Returns:
        list[dict]: Each dict contains card info, total_seen, total_correct,
        weakness_score (0–1), weakest_direction, and dir_weakness.
        Sorted DESC by weakness_score.

    Notes:
        Only cards seen at least twice with a non-zero weakness are returned.
        Ranking reads plain (card_id, direction, seen, correct) tuples instead of
        ORM objects, and loads full card rows only for the `limit` winners —
        hydrating every Card and CardStat dominated this call's cost.
    """
    rows = (
        db.query(CardStat.card_id, CardStat.direction, CardStat.times_seen, CardStat.times_correct)
        .join(Card, Card.id == CardStat.card_id)
        .filter(CardStat.user_id == user_id, Card.is_active.is_(True))
        .order_by(CardStat.card_id, CardStat.id)
        .all()
    )

    def _dir_weakness(seen: int, correct: int) -> float:
        return 1.0 if seen == 0 else 1.0 - correct / seen

    # card_id -> [total_seen, total_correct, weakest_direction, dir_weakness]
    agg: dict[int, list] = {}
    for card_id, direction, seen, correct in rows:
        w = _dir_weakness(seen, correct)
        a = agg.get(card_id)
        if a is None:
            agg[card_id] = [seen, correct, direction, w]
            continue
        a[0] += seen
        a[1] += correct
        if w > a[3]:  # strict: first direction wins ties, as max() did
            a[2], a[3] = direction, w

    ranked = []
    for card_id, (seen, correct, direction, dir_w) in agg.items():
        if seen < 2:
            continue
        weakness = 1.0 - correct / seen
        if weakness > 0:
            ranked.append((card_id, seen, correct, weakness, direction, dir_w))
    ranked.sort(key=lambda r: (-r[3], -r[5], r[0]))
    ranked = ranked[:limit]
    if not ranked:
        return []

    cards = {
        card.id: (card, subject, topic)
        for card, subject, topic in (
            db.query(Card, Deck.subject, Deck.topic)
            .join(Deck, Deck.id == Card.deck_id)
            .filter(Card.id.in_([r[0] for r in ranked]))
            .all()
        )
    }

    results = []
    for card_id, seen, correct, weakness, direction, dir_w in ranked:
        card, subject, topic = cards[card_id]
        results.append({
            "card_id": card.id,
            "term": card.term,
            "definition": card.definition,
            "native": card.native,
            "subject": subject,
            "topic": topic,
            "total_seen": seen,
            "total_correct": correct,
            "weakness_score": weakness,
            "weakest_direction": direction,
            "dir_weakness": dir_w,
        })
    return results


def log_study_day(db: Session, user_id: int, cards_seen: int) -> None:
    """
    Record or update today's study log entry for a user.

    Args:
        db (Session): SQLAlchemy session.
        user_id (int): ID of the user who studied.
        cards_seen (int): Number of cards answered in the completed session.

    Notes:
        Upserts on (user_id, study_date). Idempotent — increments sessions
        and cards_seen on repeat calls the same day.
    """
    today = datetime.now(timezone.utc).date()
    log = (
        db.query(StudyLog)
        .filter(StudyLog.user_id == user_id, StudyLog.study_date == today)
        .first()
    )
    if log:
        log.sessions += 1
        log.cards_seen += cards_seen
    else:
        db.add(StudyLog(user_id=user_id, study_date=today, sessions=1, cards_seen=cards_seen))
    db.commit()


def get_streak(db: Session, user_id: int) -> dict:
    """
    Calculate the current and longest daily study streak for a user.

    Args:
        db (Session): SQLAlchemy session.
        user_id (int): Filter study logs to this user.

    Returns:
        dict: Keys — current_streak, longest_streak, total_days,
        studied_today, studied_dates_last_30.

    Notes:
        Streak is calculated in UTC calendar days. Breaks on any missing day.
    """
    logs = (
        db.query(StudyLog)
        .filter(StudyLog.user_id == user_id)
        .order_by(StudyLog.study_date)
        .all()
    )

    if not logs:
        return {
            "current_streak": 0, "longest_streak": 0,
            "total_days": 0, "studied_today": False,
            "studied_dates_last_30": [],
        }

    log_dates  = {log.study_date for log in logs}
    today      = datetime.now(timezone.utc).date()
    studied_today = today in log_dates

    current_streak = 0
    check = today
    while check in log_dates:
        current_streak += 1
        check -= timedelta(days=1)

    sorted_dates = sorted(log_dates)
    longest = cur = 1
    for i in range(1, len(sorted_dates)):
        if (sorted_dates[i] - sorted_dates[i - 1]).days == 1:
            cur += 1
            longest = max(longest, cur)
        else:
            cur = 1

    studied_dates_last_30 = sorted(
        d.isoformat()
        for d in (today - timedelta(days=i) for i in range(30))
        if d in log_dates
    )

    total_cards_seen = sum(log.cards_seen for log in logs)
    avg_per_day      = round(total_cards_seen / len(logs)) if logs else 0

    return {
        "current_streak":      current_streak,
        "longest_streak":      longest,
        "total_days":          len(logs),
        "studied_today":       studied_today,
        "studied_dates_last_30": studied_dates_last_30,
        "total_cards_seen":    total_cards_seen,
        "avg_cards_per_day":   avg_per_day,
    }
