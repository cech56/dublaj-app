import os
from datetime import datetime, timezone
from typing import Generator

import jwt
from jwt import PyJWKClient
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import BigInteger, DateTime, Integer, String, UniqueConstraint, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

router = APIRouter(prefix="/api", tags=["wallet"])
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
engine = None
SessionLocal = None
if DATABASE_URL:
    if DATABASE_URL.startswith("postgres://"):
        DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
    elif DATABASE_URL.startswith("postgresql://"):
        DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_recycle=300)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
_jwks = None


class Base(DeclarativeBase):
    pass


class Wallet(Base):
    __tablename__ = "wallets"
    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    paid_minutes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    free_minutes: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    free_period: Mapped[str] = mapped_column(String(7), default="", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)


class WalletLedger(Base):
    __tablename__ = "wallet_ledger"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    free_delta: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    paid_delta: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    reference: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    __table_args__ = (UniqueConstraint("event_type", "reference", name="uq_wallet_ledger_event_reference"),)


def init_wallet_db():
    if engine:
        Base.metadata.create_all(engine)


def get_db() -> Generator[Session, None, None]:
    if SessionLocal is None:
        raise HTTPException(503, "Wallet database is not configured. Set DATABASE_URL.")
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def current_user_id(authorization: str = Header(default="")) -> str:
    global _jwks
    if not SUPABASE_URL:
        raise HTTPException(503, "Authentication is not configured. Set SUPABASE_URL.")
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "A valid Supabase access token is required.")
    token = authorization[7:].strip()
    try:
        if _jwks is None:
            _jwks = PyJWKClient(f"{SUPABASE_URL}/auth/v1/.well-known/jwks.json", cache_jwk_set=True, lifespan=600)
        signing_key = _jwks.get_signing_key_from_jwt(token)
        claims = jwt.decode(token, signing_key.key, algorithms=["ES256", "RS256", "EdDSA"],
            audience="authenticated", issuer=f"{SUPABASE_URL}/auth/v1",
            options={"require": ["exp", "sub", "iss", "aud"]})
        return str(claims["sub"])
    except Exception:
        raise HTTPException(401, "Invalid or expired access token.")


def _period(now: datetime) -> str:
    return now.strftime("%Y-%m")


def _get_wallet(db: Session, user_id: str) -> Wallet:
    wallet = db.execute(select(Wallet).where(Wallet.user_id == user_id).with_for_update()).scalar_one_or_none()
    if wallet is None:
        wallet = Wallet(user_id=user_id, paid_minutes=0, free_minutes=10, free_period=_period(datetime.now(timezone.utc)))
        db.add(wallet)
        db.flush()
        db.add(WalletLedger(user_id=user_id, event_type="monthly_free", free_delta=10, paid_delta=0, reference=f"{user_id}:{wallet.free_period}"))
        db.flush()
    current_period = _period(datetime.now(timezone.utc))
    if wallet.free_period != current_period:
        wallet.free_minutes = 10
        wallet.free_period = current_period
        wallet.updated_at = datetime.now(timezone.utc)
        db.add(WalletLedger(user_id=user_id, event_type="monthly_free", free_delta=10, paid_delta=0, reference=f"{user_id}:{current_period}"))
        db.flush()
    return wallet


class ConsumeRequest(BaseModel):
    minutes: int = Field(gt=0, le=180)
    job_id: str = Field(min_length=1, max_length=128)


@router.get("/wallet")
def wallet_summary(user_id: str = Depends(current_user_id), db: Session = Depends(get_db)):
    wallet = _get_wallet(db, user_id)
    db.commit()
    return {"free_minutes": wallet.free_minutes, "paid_minutes": wallet.paid_minutes,
        "total_minutes": wallet.free_minutes + wallet.paid_minutes,
        "monthly_free_allowance": 10, "period": wallet.free_period}


FREE_MAX_VIDEO_MINUTES = int(os.getenv("FREE_MAX_VIDEO_MINUTES", "5"))


def charge_minutes(db: Session, user_id: str, minutes: int, job_id: str) -> dict:
    """Deduct minutes once per job (free minutes first). Raises 402 when not enough."""
    wallet = _get_wallet(db, user_id)
    reference = f"{user_id}:{job_id}"
    existing = db.execute(select(WalletLedger).where(
        WalletLedger.event_type == "consume", WalletLedger.reference == reference)).scalar_one_or_none()
    if existing:
        db.commit()
        return {"ok": True, "already_charged": True, "free_minutes": wallet.free_minutes, "paid_minutes": wallet.paid_minutes}
    available = wallet.free_minutes + wallet.paid_minutes
    if available < minutes:
        db.rollback()
        raise HTTPException(402, "Yeterli dakikan yok. Bir paket seç veya dakika yükle.")
    if wallet.paid_minutes == 0 and minutes > FREE_MAX_VIDEO_MINUTES:
        db.rollback()
        raise HTTPException(402, f"Ücretsiz kullanımda video en fazla {FREE_MAX_VIDEO_MINUTES} dakika olabilir. Daha uzun videolar için paket al.")
    free_used = min(wallet.free_minutes, minutes)
    paid_used = minutes - free_used
    wallet.free_minutes -= free_used
    wallet.paid_minutes -= paid_used
    wallet.updated_at = datetime.now(timezone.utc)
    db.add(WalletLedger(user_id=user_id, event_type="consume", free_delta=-free_used,
        paid_delta=-paid_used, reference=reference))
    db.commit()
    return {"ok": True, "charged_minutes": minutes, "free_used": free_used,
        "paid_used": paid_used, "free_minutes": wallet.free_minutes, "paid_minutes": wallet.paid_minutes}


def refund_job(db: Session, user_id: str, job_id: str) -> bool:
    """Give back the minutes charged for a failed job, once."""
    reference = f"{user_id}:{job_id}"
    charge = db.execute(select(WalletLedger).where(
        WalletLedger.event_type == "consume", WalletLedger.reference == reference)).scalar_one_or_none()
    if charge is None:
        return False
    already = db.execute(select(WalletLedger).where(
        WalletLedger.event_type == "refund", WalletLedger.reference == reference)).scalar_one_or_none()
    if already:
        return False
    wallet = _get_wallet(db, user_id)
    # Free minutes from an earlier month are not restored after the monthly reset.
    restore_free = -charge.free_delta if charge.created_at and _period(charge.created_at) == wallet.free_period else 0
    wallet.free_minutes += restore_free
    wallet.paid_minutes += -charge.paid_delta
    wallet.updated_at = datetime.now(timezone.utc)
    db.add(WalletLedger(user_id=user_id, event_type="refund", free_delta=restore_free,
        paid_delta=-charge.paid_delta, reference=reference))
    db.commit()
    return True


def run_with_session(fn, *args):
    if SessionLocal is None:
        raise HTTPException(503, "Wallet database is not configured. Set DATABASE_URL.")
    db = SessionLocal()
    try:
        return fn(db, *args)
    finally:
        db.close()


@router.post("/wallet/consume")
def consume_minutes(payload: ConsumeRequest, user_id: str = Depends(current_user_id), db: Session = Depends(get_db)):
    return charge_minutes(db, user_id, payload.minutes, payload.job_id)
