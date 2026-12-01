from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import Base


@pytest.fixture
def database_engine(tmp_path) -> Iterator[Engine]:
	engine = create_engine(
		f"sqlite:///{tmp_path / 'test-netpulse.db'}",
		connect_args={"check_same_thread": False},
	)
	try:
		Base.metadata.create_all(bind=engine)
		yield engine
	finally:
		engine.dispose()


@pytest.fixture
def database_session_factory(database_engine: Engine) -> sessionmaker[Session]:
	return sessionmaker(
		bind=database_engine,
		autoflush=False,
		autocommit=False,
	)


@pytest.fixture
def database_session(database_session_factory: sessionmaker[Session]) -> Iterator[Session]:
	with database_session_factory() as session:
		yield session