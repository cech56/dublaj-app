"""Google Play purchase verification and minute crediting.

The Android app never credits minutes itself. It sends the purchase token to
this endpoint; the server asks the Google Play Developer API whether the
purchase is real, belongs to this account and has not been credited before,
then adds minutes to the wallet ledger and consumes / acknowledges it.
"""
import hashlib
import json
import os
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.wallet import WalletLedger, _get_wallet, current_user_id, get_db

router = APIRouter(prefix="/api/billing", tags=["billing"])

PACKAGE_NAME = os.getenv("GOOGLE_PLAY_PACKAGE_NAME", "com.vortexapp.dublaj").strip()
API_ROOT = "https://androidpublisher.googleapis.com/androidpublisher/v3/applications"
SCOPE = "https://www.googleapis.com/auth/androidpublisher"

# product id -> minutes granted and Play product type ("subs" credits once per
# billing period / order, "inapp" is a consumable one-time top-up).
DEFAULT_PRODUCTS = {
    "dub_laj_starter_100_monthly": {"minutes": 100, "type": "subs"},
    "dub_laj_pro_500_monthly": {"minutes": 500, "type": "subs"},
    "dub_laj_studio_1000_monthly": {"minutes": 1000, "type": "subs"},
    "dub_laj_topup_50": {"minutes": 50, "type": "inapp"},
    "dub_laj_topup_100": {"minutes": 100, "type": "inapp"},
}


def load_products():
    raw = os.getenv("GOOGLE_PLAY_PRODUCTS", "").strip()
    if not raw:
        return dict(DEFAULT_PRODUCTS)
    products = json.loads(raw)
    for product_id, item in products.items():
        if int(item.get("minutes", 0)) <= 0 or item.get("type") not in {"subs", "inapp"}:
            raise ValueError(f"Invalid GOOGLE_PLAY_PRODUCTS entry: {product_id}")
    return products


PRODUCTS = load_products()


def account_hash(user_id: str) -> str:
    """Value the app passes as obfuscatedAccountId (SHA-256 hex, 64 chars)."""
    return hashlib.sha256(user_id.encode("utf-8")).hexdigest()


class PlayApi:
    """Thin wrapper so tests can replace the Google calls."""

    def __init__(self):
        self._session = None

    def _authed(self):
        if self._session is None:
            raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
            if not raw:
                raise HTTPException(503, "Google Play verification is not configured. Set GOOGLE_SERVICE_ACCOUNT_JSON.")
            from google.oauth2 import service_account
            from google.auth.transport.requests import AuthorizedSession
            credentials = service_account.Credentials.from_service_account_info(json.loads(raw), scopes=[SCOPE])
            self._session = AuthorizedSession(credentials)
        return self._session

    def _call(self, method, path, **kwargs):
        response = self._authed().request(method, f"{API_ROOT}/{quote(PACKAGE_NAME)}/{path}", timeout=20, **kwargs)
        if response.status_code in (400, 404, 410):
            raise HTTPException(400, "Google Play bu satın almayı tanımadı.")
        if response.status_code >= 300:
            raise HTTPException(502, f"Google Play doğrulaması başarısız ({response.status_code}).")
        return response.json() if response.content else {}

    def get_product(self, product_id, token):
        return self._call("GET", f"purchases/products/{quote(product_id)}/tokens/{quote(token)}")

    def consume_product(self, product_id, token):
        self._call("POST", f"purchases/products/{quote(product_id)}/tokens/{quote(token)}:consume")

    def get_subscription(self, token):
        return self._call("GET", f"purchases/subscriptionsv2/tokens/{quote(token)}")

    def acknowledge_subscription(self, product_id, token):
        self._call("POST", f"purchases/subscriptions/{quote(product_id)}/tokens/{quote(token)}:acknowledge", json={})


play_api = PlayApi()


def get_play_api():
    return play_api


class VerifyRequest(BaseModel):
    product_id: str = Field(min_length=1, max_length=128)
    purchase_token: str = Field(min_length=10, max_length=4096)


def _credit(db: Session, user_id: str, event_type: str, reference: str, minutes: int):
    """Add paid minutes once per (event_type, reference). Returns True if newly credited."""
    existing = db.execute(select(WalletLedger).where(
        WalletLedger.event_type == event_type, WalletLedger.reference == reference)).scalar_one_or_none()
    if existing:
        if existing.user_id != user_id:
            db.rollback()
            raise HTTPException(409, "Bu satın alma başka bir hesaba tanımlanmış.")
        return False
    wallet = _get_wallet(db, user_id)
    wallet.paid_minutes += minutes
    wallet.updated_at = datetime.now(timezone.utc)
    db.add(WalletLedger(user_id=user_id, event_type=event_type, free_delta=0, paid_delta=minutes, reference=reference))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return False
    return True


def _check_owner(obfuscated_id, user_id):
    if not obfuscated_id or obfuscated_id != account_hash(user_id):
        raise HTTPException(403, "Bu satın alma bu hesaba ait değil.")


@router.get("/products")
def list_products():
    return {"package_name": PACKAGE_NAME,
        "products": [{"product_id": pid, **item} for pid, item in PRODUCTS.items()]}


@router.post("/google-play/verify")
def verify_purchase(payload: VerifyRequest, user_id: str = Depends(current_user_id),
        db: Session = Depends(get_db), api: PlayApi = Depends(get_play_api)):
    product = PRODUCTS.get(payload.product_id)
    if product is None:
        raise HTTPException(400, "Bilinmeyen paket.")
    minutes = int(product["minutes"])
    token = payload.purchase_token

    if product["type"] == "inapp":
        purchase = api.get_product(payload.product_id, token)
        if purchase.get("purchaseState") == 2:
            return {"ok": False, "status": "pending", "message": "Ödeme bekleniyor. Onaylanınca dakikalar yüklenecek."}
        if purchase.get("purchaseState") != 0:
            raise HTTPException(400, "Satın alma iptal edilmiş veya geçersiz.")
        _check_owner(purchase.get("obfuscatedExternalAccountId"), user_id)
        reference = "token:" + hashlib.sha256(token.encode("utf-8")).hexdigest()
        credited = _credit(db, user_id, "gp_inapp", reference, minutes)
        if purchase.get("consumptionState") == 0:
            try:
                api.consume_product(payload.product_id, token)
            except HTTPException:
                pass  # credited already; the app resends on next launch and we retry consume
    else:
        purchase = api.get_subscription(token)
        state = purchase.get("subscriptionState")
        if state == "SUBSCRIPTION_STATE_PENDING":
            return {"ok": False, "status": "pending", "message": "Ödeme bekleniyor. Onaylanınca dakikalar yüklenecek."}
        if state not in {"SUBSCRIPTION_STATE_ACTIVE", "SUBSCRIPTION_STATE_IN_GRACE_PERIOD"}:
            raise HTTPException(400, "Abonelik aktif değil.")
        if not any(item.get("productId") == payload.product_id for item in purchase.get("lineItems", [])):
            raise HTTPException(400, "Abonelik bu pakete ait değil.")
        _check_owner((purchase.get("externalAccountIdentifiers") or {}).get("obfuscatedExternalAccountId"), user_id)
        order_id = purchase.get("latestOrderId")
        if not order_id:
            raise HTTPException(502, "Google Play sipariş numarası döndürmedi.")
        # Each renewal has a new order id, so minutes are credited once per billing period.
        credited = _credit(db, user_id, "gp_subs", "order:" + order_id, minutes)
        if purchase.get("acknowledgementState") == "ACKNOWLEDGEMENT_STATE_PENDING":
            try:
                api.acknowledge_subscription(payload.product_id, token)
            except HTTPException:
                pass

    wallet = _get_wallet(db, user_id)
    db.commit()
    return {"ok": True, "status": "credited" if credited else "already_credited",
        "credited_minutes": minutes if credited else 0,
        "free_minutes": wallet.free_minutes, "paid_minutes": wallet.paid_minutes,
        "total_minutes": wallet.free_minutes + wallet.paid_minutes}
