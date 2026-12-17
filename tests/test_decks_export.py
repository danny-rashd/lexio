import pytest

from app.models.card import Card, Deck


@pytest.fixture
def deck_with_cards(db_session):
    deck = Deck(category="general", subject="azure", topic="az-204")
    db_session.add(deck)
    db_session.flush()
    db_session.add(Card(
        deck_id=deck.id,
        term="Event Grid",
        definition="Event-driven service",
        sentence="Use Event Grid for reactive flows.",
        notes="Compare with Service Bus.",
        distractors="Service Bus|Event Hub",
        idempotency_key="k1",
    ))
    db_session.commit()
    return deck


def _login(client):
    res = client.post("/api/auth/login", json={"username": "testuser", "password": "testpass"})
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def test_export_writes_all_seven_columns(client, seeded_user, deck_with_cards):
    res = client.get(f"/api/decks/{deck_with_cards.id}/export", headers=_login(client))
    assert res.status_code == 200

    body = res.content.decode("utf-8")
    lines = [ln for ln in body.splitlines() if not ln.startswith("#")]
    assert lines[0] == "term,definition,native,sentence,ipa,notes,distractors"
    assert "Service Bus|Event Hub" in lines[1]
    assert "Compare with Service Bus." in lines[1]


def test_exported_file_reimports_with_distractors_intact(client, seeded_user, deck_with_cards, tmp_path):
    from app.services.importer import parse_vocab_file

    res = client.get(f"/api/decks/{deck_with_cards.id}/export", headers=_login(client))
    path = tmp_path / "deck.csv"
    path.write_bytes(res.content)

    rows = parse_vocab_file(path)
    assert rows[0]["distractors"] == "Service Bus|Event Hub"
    assert rows[0]["notes"] == "Compare with Service Bus."
