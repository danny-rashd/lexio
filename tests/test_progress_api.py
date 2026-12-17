import json
from datetime import date, timedelta

import pytest

from app.models.card import Card, Deck
from app.models.essay import EssaySubmission
from app.models.progress import CardStat, QuizSession
from app.models.settings import UserSetting
from app.services.importer import compute_idempotency_key


def _login(client):
    res = client.post("/api/auth/login", json={"username": "testuser", "password": "testpass"})
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _deck(db, subject, topic="vocab"):
    deck = Deck(category="language", subject=subject, topic=topic)
    db.add(deck)
    db.flush()
    return deck


def _card(db, deck, term, active=True):
    card = Card(
        deck_id=deck.id, term=term, definition=f"{term}-def", is_active=active,
        idempotency_key=compute_idempotency_key("language", deck.subject, deck.topic, term),
    )
    db.add(card)
    db.flush()
    return card


def _stat(db, user_id, card, direction="word_to_meaning", seen=4, correct=1, due=None, interval=1):
    db.add(CardStat(
        user_id=user_id, card_id=card.id, direction=direction, times_seen=seen,
        times_correct=correct, srs_due_date=due, srs_interval=interval,
    ))


@pytest.fixture
def studied(db_session, seeded_user):
    """Two decks with a mix of new, learning, mature, overdue and inactive cards."""
    db, uid, today = db_session, seeded_user.id, date.today()
    es, fr = _deck(db, "spanish"), _deck(db, "french")
    hola, adios, gato, perro = (_card(db, es, t) for t in ("hola", "adios", "gato", "perro"))
    viejo = _card(db, es, "viejo", active=False)
    chat, chien = _card(db, fr, "chat"), _card(db, fr, "chien")

    _stat(db, uid, hola, due=today - timedelta(days=2))                       # overdue
    _stat(db, uid, hola, "meaning_to_word", seen=2, correct=2, due=today + timedelta(days=3), interval=30)
    _stat(db, uid, adios, due=today + timedelta(days=1), interval=30)         # mature
    _stat(db, uid, gato, due=today, interval=3)                               # learning, due today
    _stat(db, uid, viejo, due=today - timedelta(days=1))                      # inactive: ignored
    _stat(db, uid, chat, seen=3, correct=0)                                   # seen, never scheduled
    db.add(QuizSession(user_id=uid, mode="mcq", scope="test", deck_id=es.id, direction="1_and_2",
                       total=20, finished_at=today))
    db.commit()
    return {"es": es, "fr": fr, "hola": hola, "chat": chat, "perro": perro, "chien": chien}


def test_deck_stats_returns_every_deck_in_one_request(client, studied):
    res = client.get("/api/progress/deck-stats", headers=_login(client))
    assert res.status_code == 200
    by_id = {s["deck_id"]: s for s in res.json()}
    es = by_id[studied["es"].id]
    assert (es["total_cards"], es["cards_seen"], es["total_seen"], es["total_correct"]) == (4, 3, 14, 5)
    assert es["due_count"] == 2  # hola (overdue) + gato (today); inactive viejo excluded
    fr = by_id[studied["fr"].id]
    assert (fr["total_cards"], fr["cards_seen"], fr["due_count"]) == (2, 1, 0)


def test_deck_stats_matches_single_deck_endpoint(client, studied):
    h = _login(client)
    batch = {s["deck_id"]: s for s in client.get("/api/progress/deck-stats", headers=h).json()}
    for deck in (studied["es"], studied["fr"]):
        assert client.get(f"/api/progress/stats?deck_id={deck.id}", headers=h).json() == batch[deck.id]


def test_dashboard_srs_health_and_directions(client, studied):
    res = client.get("/api/progress/dashboard", headers=_login(client))
    subjects = {s["subject"]: s for s in res.json()["subjects"]}
    es = subjects["spanish"]
    assert es["srs_health"] == {"new": 1, "learning": 1, "mature": 1, "overdue": 1}
    assert es["directions"]["meaning_to_word"] == {"seen": 2, "correct": 2, "rate": 1.0}
    assert es["quiz_cards_total"] == 20
    assert subjects["french"]["srs_health"] == {"new": 2, "learning": 0, "mature": 0, "overdue": 0}


def test_due_forecast_counts_each_card_once_per_day(client, studied):
    days = client.get("/api/progress/due-forecast", headers=_login(client)).json()
    assert [d["count"] for d in days] == [2, 1, 0, 1, 0, 0, 0]


def test_due_forecast_skips_hidden_subjects(client, db_session, seeded_user, studied):
    db_session.add(UserSetting(user_id=seeded_user.id, key="hidden_subjects", value=json.dumps(["spanish"])))
    db_session.commit()
    days = client.get("/api/progress/due-forecast", headers=_login(client)).json()
    assert sum(d["count"] for d in days) == 0


def test_weakest_accepts_progress_screen_limit(client, studied):
    # The Progress screen requests limit=500; it used to be rejected with 422.
    res = client.get("/api/progress/weakest?limit=500", headers=_login(client))
    assert res.status_code == 200
    assert [c["term"] for c in res.json()] == ["chat", "adios", "gato", "hola"]


def test_essay_stats_route_not_shadowed_by_essay_id(client, db_session, seeded_user):
    # /stats was declared after /{essay_id}, so "stats" was parsed as an id -> 422.
    db_session.add(EssaySubmission(user_id=seeded_user.id, language="spanish", text="hola",
                                   word_count=1, overall_score=80.0, evaluation="{}"))
    db_session.commit()
    res = client.get("/api/essay/stats", headers=_login(client))
    assert res.status_code == 200
    assert res.json()["total"] == 1
