"""Focused unit tests for M1 Task T2.1: exceptions, Base, and UTCDateTime."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path

import pytest
from sqlalchemy import String, create_engine
from sqlalchemy.dialects import sqlite as sqlite_dialect
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from hub.db.base import Base
from hub.db.exceptions import AuditImmutabilityError, DatabaseInitializationError
from hub.db.types import UTCDateTime


class _UndefinedOffsetTZ(tzinfo):
    """Custom tzinfo returning None from utcoffset() to test undefined-offset rejection."""

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str:
        return "UNDEF"


class _TestBase(DeclarativeBase):
    """Isolated declarative base so test tables never pollute hub.db.base.Base.metadata."""


class _SampleRecord(_TestBase):
    __tablename__ = "t2_1_sample_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    optional_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


def test_exceptions_and_base_contracts() -> None:
    assert issubclass(DatabaseInitializationError, RuntimeError)
    assert issubclass(AuditImmutabilityError, RuntimeError)
    assert issubclass(Base, DeclarativeBase)
    assert UTCDateTime.cache_ok is True


def test_utcdatetime_rejects_naive_and_undefined_offset() -> None:
    col_type = UTCDateTime()
    dialect = sqlite_dialect.dialect()

    with pytest.raises(ValueError, match="timezone-aware"):
        col_type.process_bind_param(datetime(2026, 12, 19, 12, 0, 0), dialect)

    with pytest.raises(ValueError, match="defined UTC offset"):
        col_type.process_bind_param(datetime(2026, 12, 19, 12, 0, 0, tzinfo=_UndefinedOffsetTZ()), dialect)

    with pytest.raises(ValueError, match="datetime instance"):
        col_type.process_bind_param(date(2026, 12, 19), dialect)  # type: ignore[arg-type]


def test_utcdatetime_converts_and_normalizes_direct_calls() -> None:
    col_type = UTCDateTime()
    dialect = sqlite_dialect.dialect()

    ist = timezone(timedelta(hours=5, minutes=30))
    aware_ist = datetime(2026, 12, 19, 18, 30, 15, 123456, tzinfo=ist)
    bound = col_type.process_bind_param(aware_ist, dialect)

    assert bound is not None
    assert bound.tzinfo is timezone.utc
    assert bound == datetime(2026, 12, 19, 13, 0, 15, 123456, tzinfo=timezone.utc)

    # Naive value returned from driver is attached to timezone.utc
    res_from_naive = col_type.process_result_value(datetime(2026, 12, 19, 13, 0, 15, 123456), dialect)
    assert res_from_naive is not None
    assert res_from_naive.tzinfo is timezone.utc
    assert res_from_naive == datetime(2026, 12, 19, 13, 0, 15, 123456, tzinfo=timezone.utc)

    # Non-UTC value returned from driver is normalized to timezone.utc
    res_from_ist = col_type.process_result_value(aware_ist, dialect)
    assert res_from_ist is not None
    assert res_from_ist.tzinfo is timezone.utc
    assert res_from_ist == datetime(2026, 12, 19, 13, 0, 15, 123456, tzinfo=timezone.utc)

    # None handling
    assert col_type.process_bind_param(None, dialect) is None
    assert col_type.process_result_value(None, dialect) is None


def test_utcdatetime_sqlite_orm_roundtrip_and_rejection(tmp_path: Path) -> None:
    db_file = tmp_path / "t2_1_types.db"
    engine = create_engine(f"sqlite:///{db_file}", future=True)
    _TestBase.metadata.create_all(engine)

    try:
        ist = timezone(timedelta(hours=5, minutes=30))
        minus_four = timezone(timedelta(hours=-4))
        src_created = datetime(2026, 12, 19, 22, 30, 0, 654321, tzinfo=ist)
        src_optional = datetime(2026, 12, 19, 10, 0, 0, tzinfo=minus_four)

        with Session(engine) as session:
            session.add(_SampleRecord(id="rec-1", created_at=src_created, optional_at=src_optional))
            session.add(_SampleRecord(id="rec-null", created_at=src_created, optional_at=None))
            session.commit()

        with Session(engine) as session:
            row1 = session.get(_SampleRecord, "rec-1")
            assert row1 is not None
            assert row1.created_at.tzinfo is timezone.utc
            assert row1.created_at == datetime(2026, 12, 19, 17, 0, 0, 654321, tzinfo=timezone.utc)
            assert row1.optional_at is not None
            assert row1.optional_at.tzinfo is timezone.utc
            assert row1.optional_at == datetime(2026, 12, 19, 14, 0, 0, tzinfo=timezone.utc)

            row_null = session.get(_SampleRecord, "rec-null")
            assert row_null is not None
            assert row_null.optional_at is None

        # Naive and undefined-offset datetimes fail during ORM flush
        with Session(engine) as session:
            session.add(_SampleRecord(id="bad-naive", created_at=datetime(2026, 12, 19, 12, 0, 0)))
            with pytest.raises(StatementError, match="timezone-aware"):
                session.commit()
            session.rollback()

        with Session(engine) as session:
            session.add(
                _SampleRecord(
                    id="bad-undef",
                    created_at=datetime(2026, 12, 19, 12, 0, 0, tzinfo=_UndefinedOffsetTZ()),
                )
            )
            with pytest.raises(StatementError, match="defined UTC offset"):
                session.commit()
            session.rollback()
    finally:
        engine.dispose()
