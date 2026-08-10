from datetime import datetime

from pydantic import BaseModel


class DeckResponse(BaseModel):
    id: int
    category: str
    subject: str
    topic: str
    created_at: datetime
    card_count: int = 0
    subject_card_count: int = 0


class CardCreate(BaseModel):
    deck_id: int
    term: str
    definition: str
    native: str | None = None
    sentence: str | None = None
    ipa: str | None = None
    notes: str | None = None
    distractors: str | None = None
    source_log_id: int | None = None


class CardUpdate(BaseModel):
    term: str
    definition: str
    native: str = ''
    sentence: str = ''
    ipa: str = ''
    notes: str = ''
    distractors: str | None = None


class CardResponse(BaseModel):
    id: int
    deck_id: int
    term: str
    definition: str
    native: str | None
    sentence: str | None
    ipa: str | None
    notes: str | None
    distractors: str | None
    idempotency_key: str
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class ImportBatchResponse(BaseModel):
    id: int
    deck_id: int
    source_file: str
    rows_parsed: int | None
    rows_inserted: int | None
    rows_skipped: int | None
    imported_at: datetime

    model_config = {"from_attributes": True}
