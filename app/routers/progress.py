import random as _random
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.card import Card, Deck
from app.models.essay import EssaySubmission
from app.models.immersion import ImmersionLog
from app.models.progress import CardStat, QuizSession, StudyLog
from app.models.settings import UserSetting
from app.models.user import User
from app.routers.auth import get_current_user
from app.services.progress import get_streak, get_weakest_cards

router = APIRouter(prefix="/api/progress", tags=["progress"])


@router.get("/weakest")
def weakest_cards(
    limit: int = Query(default=20, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    return get_weakest_cards(db, current_user.id, limit=limit)


def _deck_stats(db: Session, user_id: int, decks: list[Deck]) -> list[dict]:
    """
    Compute per-deck study stats for several decks with three grouped queries.

    Args:
        db (Session): Database session.
        user_id (int): Stats are scoped to this user.
        decks (list[Deck]): Decks to report on.

    Returns:
        list[dict]: One stats dict per deck, in the order given.

    Notes:
        Only active cards count. Aggregation happens in SQL so the cost does not
        grow with the number of CardStat rows loaded into Python.
    """
    if not decks:
        return []
    ids = [d.id for d in decks]
    today = date.today()

    totals = dict(
        db.query(Card.deck_id, func.count(Card.id))
        .filter(Card.deck_id.in_(ids), Card.is_active.is_(True))
        .group_by(Card.deck_id)
        .all()
    )

    def _stat_query(*cols):
        return (
            db.query(Card.deck_id, *cols)
            .join(Card, Card.id == CardStat.card_id)
            .filter(CardStat.user_id == user_id, Card.deck_id.in_(ids), Card.is_active.is_(True))
        )

    seen_rows = {
        deck_id: (cards_seen, total_seen or 0, total_correct or 0)
        for deck_id, cards_seen, total_seen, total_correct in _stat_query(
            func.count(func.distinct(CardStat.card_id)),
            func.sum(CardStat.times_seen),
            func.sum(CardStat.times_correct),
        ).group_by(Card.deck_id).all()
    }
    due = dict(
        _stat_query(func.count(func.distinct(CardStat.card_id)))
        .filter(CardStat.srs_due_date.isnot(None), CardStat.srs_due_date <= today)
        .group_by(Card.deck_id)
        .all()
    )

    result = []
    for deck in decks:
        cards_seen, total_seen, total_correct = seen_rows.get(deck.id, (0, 0, 0))
        result.append({
            "deck_id":       deck.id,
            "category":      deck.category,
            "subject":       deck.subject,
            "topic":         deck.topic,
            "total_cards":   totals.get(deck.id, 0),
            "cards_seen":    cards_seen,
            "total_seen":    total_seen,
            "total_correct": total_correct,
            "correct_rate":  round(total_correct / total_seen, 4) if total_seen else 0.0,
            "due_count":     due.get(deck.id, 0),
        })
    return result


@router.get("/stats")
def deck_stats(
    deck_id: int = Query(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    deck = db.query(Deck).filter(Deck.id == deck_id).first()
    if not deck:
        return {}
    return _deck_stats(db, current_user.id, [deck])[0]


@router.get("/deck-stats")
def all_deck_stats(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    """
    Return /stats for every deck in one request.

    Returns:
        list[dict]: Same shape as GET /api/progress/stats, one entry per deck.

    Notes:
        Replaces the home screen's one-request-per-deck fan-out.
    """
    decks = db.query(Deck).order_by(Deck.id).all()
    return _deck_stats(db, current_user.id, decks)


@router.get("/streak")
def streak(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    return get_streak(db, current_user.id)


@router.get("/daily-activity")
def daily_activity(
    days: int = Query(default=91, ge=7, le=365),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    today = date.today()
    start = today - timedelta(days=days - 1)

    study_logs     = db.query(StudyLog).filter(
        StudyLog.user_id == current_user.id, StudyLog.study_date >= start
    ).all()
    immersion_logs = db.query(ImmersionLog).filter(
        ImmersionLog.user_id == current_user.id,
        func.date(ImmersionLog.logged_at) >= start,
    ).all()
    essay_subs     = db.query(EssaySubmission).filter(
        EssaySubmission.user_id == current_user.id,
        func.date(EssaySubmission.submitted_at) >= start,
    ).all()

    result: dict[str, dict] = {}

    def _day(d: object) -> str:
        return str(d) if isinstance(d, date) else str(d)[:10]

    for log in study_logs:
        d = _day(log.study_date)
        result.setdefault(d, {"cards": 0, "quiz_sessions": 0, "immersion_minutes": 0, "essays": 0, "immersion_detail": []})
        result[d]["cards"]         = log.cards_seen
        result[d]["quiz_sessions"] = log.sessions

    for im in immersion_logs:
        d = _day(im.logged_at.date())
        result.setdefault(d, {"cards": 0, "quiz_sessions": 0, "immersion_minutes": 0, "essays": 0, "immersion_detail": []})
        result[d]["immersion_minutes"] += im.duration_minutes
        result[d]["immersion_detail"].append(f"{im.resource} ({_fmt_mins(im.duration_minutes)})" if im.resource else f"{_fmt_mins(im.duration_minutes)}")

    for essay in essay_subs:
        d = _day(essay.submitted_at.date())
        result.setdefault(d, {"cards": 0, "quiz_sessions": 0, "immersion_minutes": 0, "essays": 0, "immersion_detail": []})
        result[d]["essays"] += 1

    return {"days": result, "start": str(start), "end": str(today)}


def _fmt_mins(mins: int) -> str:
    h, m = divmod(mins, 60)
    return f"{h}h{m:02d}m" if h and m else (f"{h}h" if h else f"{m}m")


def _hidden_deck_ids(db: Session, user_id: int) -> set[int]:
    import json as _json
    setting = db.query(UserSetting).filter(
        UserSetting.user_id == user_id, UserSetting.key == "hidden_subjects"
    ).first()
    hidden_subjects = set(_json.loads(setting.value)) if setting else set()
    if not hidden_subjects:
        return set()
    return {
        row[0] for row in
        db.query(Deck.id).filter(Deck.subject.in_(hidden_subjects)).all()
    }


def _non_language_deck_ids(db: Session) -> set[int]:
    return {row[0] for row in db.query(Deck.id).filter(Deck.category != "language").all()}


@router.get("/due-forecast")
def due_forecast(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    """
    Return how many SRS cards are due on each of the next 7 days.

    Args:
        db (Session): Database session.
        current_user (User): Authenticated user.

    Returns:
        list[dict]: Seven entries with keys 'date', 'label', 'count'.

    Notes:
        Today's count includes all overdue cards (due_date <= today).
        Future days show only cards scheduled for exactly that date.
    """
    today = date.today()
    last = today + timedelta(days=6)
    hidden_ids = _hidden_deck_ids(db, current_user.id)
    q = (
        db.query(CardStat.card_id, CardStat.srs_due_date)
        .join(Card, Card.id == CardStat.card_id)
        .filter(
            CardStat.user_id == current_user.id,
            Card.is_active.is_(True),
            CardStat.srs_due_date.isnot(None),
            CardStat.srs_due_date <= last,
        )
    )
    if hidden_ids:
        q = q.filter(Card.deck_id.not_in(hidden_ids))

    # A card is counted once per bucket even if several of its directions fall in it.
    buckets: dict[date, set[int]] = {}
    for card_id, due in q.distinct().all():
        buckets.setdefault(max(due, today), set()).add(card_id)

    result = []
    for i in range(7):
        d = today + timedelta(days=i)
        result.append({
            "date":  str(d),
            "label": "Today" if i == 0 else d.strftime("%a"),
            "count": len(buckets.get(d, ())),
        })
    return result


@router.get("/word-of-day")
def word_of_day(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """
    Return a single featured card for today, stable across requests.

    Args:
        db (Session): Database session.
        current_user (User): Authenticated user.

    Returns:
        dict: Card fields plus 'language', 'topic', 'reason' (overdue/due/weak/new).
              Empty dict if no cards exist.

    Notes:
        Priority: overdue → due today → weakest seen → random active card.
        Deterministic within a calendar day via a seeded RNG keyed on user_id + date.
        Scoped to category='language' decks only — general-topic decks (history,
        geography, etc.) never appear here, regardless of hidden-subjects settings.
    """
    today = date.today()
    rng = _random.Random(current_user.id * 10000 + today.toordinal())
    excluded_ids = _hidden_deck_ids(db, current_user.id) | _non_language_deck_ids(db)

    def _card_ids_filtered(*filters):
        q = (
            db.query(CardStat.card_id)
            .join(Card, Card.id == CardStat.card_id)
            .filter(CardStat.user_id == current_user.id, Card.is_active.is_(True))
        )
        if excluded_ids:
            q = q.filter(Card.deck_id.not_in(excluded_ids))
        for f in filters:
            q = q.filter(f)
        return list({row[0] for row in q.all()})

    def _build(card_id: int, reason: str) -> dict:
        card = db.query(Card).filter(Card.id == card_id).first()
        deck = db.query(Deck).filter(Deck.id == card.deck_id).first()
        return {
            "card_id":    card.id,
            "deck_id":    card.deck_id,
            "term":       card.term,
            "definition": card.definition,
            "native":     card.native,
            "ipa":        card.ipa,
            "subject":    deck.subject if deck else "",
            "topic":      deck.topic if deck else "",
            "reason":     reason,
        }

    overdue_ids = _card_ids_filtered(
        CardStat.srs_due_date < today, CardStat.srs_due_date.isnot(None)
    )
    if overdue_ids:
        return _build(rng.choice(overdue_ids), "overdue")

    due_ids = _card_ids_filtered(CardStat.srs_due_date == today)
    if due_ids:
        return _build(rng.choice(due_ids), "due")

    weakest = get_weakest_cards(db, current_user.id, limit=10)
    if weakest:
        visible = [w for w in weakest if w.get("card_id") and
                   db.query(Card.deck_id).filter(Card.id == w["card_id"]).scalar() not in excluded_ids]
        if visible:
            chosen = rng.choice(visible[:min(5, len(visible))])
            return _build(chosen["card_id"], "weak")

    visible_all = [
        row[0] for row in db.query(Card.id)
        .filter(Card.is_active.is_(True))
        .filter(Card.deck_id.not_in(excluded_ids) if excluded_ids else True)
        .all()
    ]
    if not visible_all:
        return {}
    return _build(rng.choice(visible_all), "new")


@router.get("/dashboard")
def dashboard(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    today       = date.today()
    streak_data = get_streak(db, current_user.id)
    top_weakest = get_weakest_cards(db, current_user.id, limit=5)

    subject_rows = (
        db.query(Deck.subject, func.count(Card.id).label("total_cards"))
        .join(Card, Card.deck_id == Deck.id)
        .filter(Card.is_active.is_(True))
        .group_by(Deck.subject)
        .all()
    )

    def _active_stats(*cols):
        return (
            db.query(Deck.subject, *cols)
            .select_from(CardStat)
            .join(Card, Card.id == CardStat.card_id)
            .join(Deck, Deck.id == Card.deck_id)
            .filter(CardStat.user_id == current_user.id, Card.is_active.is_(True))
        )

    # Per subject + direction: seen / correct totals
    dir_rows = _active_stats(
        CardStat.direction, func.sum(CardStat.times_seen), func.sum(CardStat.times_correct)
    ).group_by(Deck.subject, CardStat.direction).all()
    dirs_by_subject: dict[str, dict] = {}
    for subject, direction, seen, correct in dir_rows:
        seen, correct = seen or 0, correct or 0
        dirs_by_subject.setdefault(subject, {})[direction] = {
            "seen": seen, "correct": correct,
            "rate": round(correct / seen, 4) if seen else 0.0,
        }

    # Per card: has it any SRS schedule, is any direction overdue, longest interval
    has_srs = func.count(CardStat.srs_due_date)
    overdue = func.max(case((CardStat.srs_due_date < today, 1), else_=0))
    max_interval = func.max(case((CardStat.srs_due_date.isnot(None), CardStat.srs_interval)))
    card_rows = _active_stats(CardStat.card_id, has_srs, overdue, max_interval).group_by(
        Deck.subject, CardStat.card_id
    ).all()
    seen_cards: dict[str, int] = {}
    health: dict[str, dict] = {}
    for subject, _card_id, srs_count, is_overdue, interval in card_rows:
        seen_cards[subject] = seen_cards.get(subject, 0) + 1
        h = health.setdefault(subject, {"learning": 0, "mature": 0, "overdue": 0})
        if not srs_count:
            continue
        if is_overdue:
            h["overdue"] += 1
        elif interval >= 21:
            h["mature"] += 1
        else:
            h["learning"] += 1

    # Quiz cards answered per subject (finished sessions for this user)
    quiz_cards_by_subject = dict(
        db.query(Deck.subject, func.sum(QuizSession.total))
        .join(Deck, QuizSession.deck_id == Deck.id)
        .filter(QuizSession.user_id == current_user.id, QuizSession.finished_at.isnot(None))
        .group_by(Deck.subject)
        .all()
    )

    subjects = []
    for subject, total_cards in subject_rows:
        directions    = dirs_by_subject.get(subject, {})
        total_seen    = sum(v["seen"] for v in directions.values())
        total_correct = sum(v["correct"] for v in directions.values())
        h = health.get(subject, {"learning": 0, "mature": 0, "overdue": 0})
        scheduled = h["learning"] + h["mature"] + h["overdue"]

        subjects.append({
            "subject":          subject,
            "total_cards":      total_cards,
            "cards_seen":       seen_cards.get(subject, 0),
            "total_seen":       total_seen,
            "correct_rate":     round(total_correct / total_seen, 4) if total_seen else 0.0,
            "directions":       directions,
            "srs_health":       {"new": total_cards - scheduled, **h},
            "quiz_cards_total": quiz_cards_by_subject.get(subject) or 0,
        })

    return {
        "streak":        streak_data,
        "weakest_cards": top_weakest,
        "subjects":      subjects,
    }
