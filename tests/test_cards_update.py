import pytest

from app.models.card import Card, Deck


@pytest.fixture
def deck_with_card(db_session):
    deck = Deck(category="general", subject="azure", topic="az-204")
    db_session.add(deck)
    db_session.flush()
    card = Card(
        deck_id=deck.id,
        term="Event Grid",
        definition="Event-driven service",
        distractors="Service Bus|Event Hub|Logic Apps",
        idempotency_key="k1",
    )
    db_session.add(card)
    db_session.commit()
    db_session.refresh(card)
    return card


def _login(client):
    res = client.post("/api/auth/login", json={"username": "testuser", "password": "testpass"})
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def test_patch_without_distractors_preserves_existing_value(client, seeded_user, deck_with_card):
    """
    Regression test for the data-loss trap: the browse-UI PATCH request never
    sends `distractors`, so a card's existing distractors must survive an
    edit that only touches other fields.
    """
    headers = _login(client)
    res = client.patch(
        f"/api/cards/{deck_with_card.id}",
        json={
            "term": deck_with_card.term,
            "definition": "Event-driven pub/sub service",
            "native": "",
            "sentence": "",
            "ipa": "",
            "notes": "",
        },
        headers=headers,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["definition"] == "Event-driven pub/sub service"
    assert body["distractors"] == "Service Bus|Event Hub|Logic Apps"


def test_patch_with_explicit_distractors_updates_value(client, seeded_user, deck_with_card):
    headers = _login(client)
    res = client.patch(
        f"/api/cards/{deck_with_card.id}",
        json={
            "term": deck_with_card.term,
            "definition": deck_with_card.definition,
            "native": "",
            "sentence": "",
            "ipa": "",
            "notes": "",
            "distractors": "Service Bus|Storage Queue",
        },
        headers=headers,
    )
    assert res.status_code == 200
    assert res.json()["distractors"] == "Service Bus|Storage Queue"


def test_patch_with_explicit_empty_distractors_clears_value(client, seeded_user, deck_with_card):
    headers = _login(client)
    res = client.patch(
        f"/api/cards/{deck_with_card.id}",
        json={
            "term": deck_with_card.term,
            "definition": deck_with_card.definition,
            "native": "",
            "sentence": "",
            "ipa": "",
            "notes": "",
            "distractors": "",
        },
        headers=headers,
    )
    assert res.status_code == 200
    assert res.json()["distractors"] is None
