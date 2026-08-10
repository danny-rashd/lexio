import pytest

from app.models.card import Card, Deck


def _login(client):
    res = client.post("/api/auth/login", json={"username": "testuser", "password": "testpass"})
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _deck_with_cards(db_session, category: str, subject: str, n: int = 5) -> Deck:
    deck = Deck(category=category, subject=subject, topic="basics")
    db_session.add(deck)
    db_session.flush()
    for i in range(n):
        db_session.add(Card(
            deck_id=deck.id,
            term=f"{subject} term {i}",
            definition=f"{subject} definition {i}",
            sentence=f"A {{{{{subject}}}}} sentence {i}.",
            idempotency_key=f"{subject}-{i}",
        ))
    db_session.commit()
    return deck


@pytest.mark.parametrize("mode", ["typing", "cloze"])
def test_general_deck_rejects_typing_and_cloze(client, seeded_user, db_session, mode):
    deck = _deck_with_cards(db_session, "general", "azure")
    res = client.post("/api/quiz/start", headers=_login(client), json={
        "scope": "test", "mode": mode, "direction": "1_only",
        "deck_id": deck.id, "card_count": 5,
    })
    assert res.status_code == 400
    assert "only available for language decks" in res.json()["detail"]


@pytest.mark.parametrize("mode", ["mcq", "flashcard"])
def test_general_deck_allows_mcq_and_flashcard(client, seeded_user, db_session, mode):
    deck = _deck_with_cards(db_session, "general", "azure")
    res = client.post("/api/quiz/start", headers=_login(client), json={
        "scope": "test", "mode": mode, "direction": "1_only",
        "deck_id": deck.id, "card_count": 5,
    })
    assert res.status_code == 201


def test_language_deck_still_allows_typing(client, seeded_user, db_session):
    deck = _deck_with_cards(db_session, "language", "spanish")
    res = client.post("/api/quiz/start", headers=_login(client), json={
        "scope": "test", "mode": "typing", "direction": "1_only",
        "deck_id": deck.id, "card_count": 5,
    })
    assert res.status_code == 201


def test_mixed_card_ids_typing_drops_general_keeps_language(client, seeded_user, db_session):
    lang = _deck_with_cards(db_session, "language", "spanish", n=3)
    gen  = _deck_with_cards(db_session, "general", "azure", n=3)
    all_ids = [c.id for c in db_session.query(Card).all()]

    res = client.post("/api/quiz/start", headers=_login(client), json={
        "scope": "big_test", "mode": "typing", "direction": "1_and_2",
        "card_count": len(all_ids), "card_ids": all_ids,
    })
    assert res.status_code == 201
    assert res.json()["total"] == 3
