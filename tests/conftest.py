import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models.user import User
from app.services.auth import hash_password


@pytest.fixture
def db_session():
    # StaticPool: a single shared connection is reused across all threads.
    # SQLAlchemy's default pool for "sqlite:///:memory:" is SingletonThreadPool,
    # which hands out a separate (and separately empty) in-memory database per
    # OS thread. FastAPI runs sync path operations in a worker thread (via
    # anyio's threadpool), which is a different thread than the one that ran
    # Base.metadata.create_all()/fixture setup here — so without StaticPool,
    # requests can intermittently hit a connection with no tables at all
    # ("no such table: users"). StaticPool avoids that by using one physical
    # connection for the whole engine regardless of calling thread.
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture
def client(db_session):
    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def seeded_user(db_session):
    user = User(
        username="testuser",
        hashed_password=hash_password("testpass"),
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user
