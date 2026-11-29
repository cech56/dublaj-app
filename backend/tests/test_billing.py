import os

os.environ["DATABASE_URL"] = "sqlite://"

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import billing, wallet

USER = "user-1"


class FakePlay:
    def __init__(self):
        self.products = {}
        self.subs = {}
        self.consumed = []
        self.acked = []

    def get_product(self, product_id, token):
        if token not in self.products:
            raise HTTPException(400, "unknown")
        return self.products[token]

    def consume_product(self, product_id, token):
        self.consumed.append(token)

    def get_subscription(self, token):
        if token not in self.subs:
            raise HTTPException(400, "unknown")
        return self.subs[token]

    def acknowledge_subscription(self, product_id, token):
        self.acked.append(token)


@pytest.fixture
def ctx():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    wallet.Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    play = FakePlay()
    state = {"user": USER}

    def db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    app = FastAPI()
    app.include_router(wallet.router)
    app.include_router(billing.router)
    app.dependency_overrides[wallet.get_db] = db
    app.dependency_overrides[wallet.current_user_id] = lambda: state["user"]
    app.dependency_overrides[billing.get_play_api] = lambda: play
    return TestClient(app), play, state


def verify(client, product_id, token):
    return client.post("/api/billing/google-play/verify", json={"product_id": product_id, "purchase_token": token})


def inapp(user=USER, state=0, consumption=0):
    return {"purchaseState": state, "consumptionState": consumption,
        "obfuscatedExternalAccountId": billing.account_hash(user)}


def sub(order, user=USER, product="dub_laj_pro_500_monthly", state="SUBSCRIPTION_STATE_ACTIVE"):
    return {"subscriptionState": state, "latestOrderId": order,
        "acknowledgementState": "ACKNOWLEDGEMENT_STATE_PENDING",
        "lineItems": [{"productId": product}],
        "externalAccountIdentifiers": {"obfuscatedExternalAccountId": billing.account_hash(user)}}


def test_topup_credits_once_and_consumes(ctx):
    client, play, _ = ctx
    play.products["tok-aaaaaaaaaa"] = inapp()
    r = verify(client, "dub_laj_topup_100", "tok-aaaaaaaaaa")
    assert r.status_code == 200 and r.json()["status"] == "credited"
    assert r.json()["paid_minutes"] == 100 and r.json()["free_minutes"] == 10
    assert play.consumed == ["tok-aaaaaaaaaa"]
    again = verify(client, "dub_laj_topup_100", "tok-aaaaaaaaaa")
    assert again.json()["status"] == "already_credited" and again.json()["paid_minutes"] == 100


def test_purchase_of_other_account_rejected(ctx):
    client, play, _ = ctx
    play.products["tok-bbbbbbbbbb"] = inapp(user="someone-else")
    assert verify(client, "dub_laj_topup_50", "tok-bbbbbbbbbb").status_code == 403


def test_token_reuse_by_other_user_rejected(ctx):
    client, play, state = ctx
    play.products["tok-cccccccccc"] = inapp()
    assert verify(client, "dub_laj_topup_50", "tok-cccccccccc").status_code == 200
    state["user"] = "user-2"
    play.products["tok-cccccccccc"] = inapp(user="user-2")
    assert verify(client, "dub_laj_topup_50", "tok-cccccccccc").status_code == 409


def test_pending_and_cancelled(ctx):
    client, play, _ = ctx
    play.products["tok-pendingxx"] = inapp(state=2)
    assert verify(client, "dub_laj_topup_50", "tok-pendingxx").json()["status"] == "pending"
    play.products["tok-cancelled"] = inapp(state=1)
    assert verify(client, "dub_laj_topup_50", "tok-cancelled").status_code == 400


def test_subscription_credits_per_renewal(ctx):
    client, play, _ = ctx
    play.subs["sub-tokenxxxx"] = sub("GPA.1-0")
    r = verify(client, "dub_laj_pro_500_monthly", "sub-tokenxxxx")
    assert r.json()["paid_minutes"] == 500 and play.acked == ["sub-tokenxxxx"]
    assert verify(client, "dub_laj_pro_500_monthly", "sub-tokenxxxx").json()["status"] == "already_credited"
    play.subs["sub-tokenxxxx"] = sub("GPA.1-0..0")
    assert verify(client, "dub_laj_pro_500_monthly", "sub-tokenxxxx").json()["paid_minutes"] == 1000


def test_subscription_wrong_product_or_expired(ctx):
    client, play, _ = ctx
    play.subs["sub-wrongprod"] = sub("GPA.2", product="dub_laj_starter_100_monthly")
    assert verify(client, "dub_laj_pro_500_monthly", "sub-wrongprod").status_code == 400
    play.subs["sub-expiredxx"] = sub("GPA.3", state="SUBSCRIPTION_STATE_EXPIRED")
    assert verify(client, "dub_laj_pro_500_monthly", "sub-expiredxx").status_code == 400


def test_unknown_product(ctx):
    client, _, _ = ctx
    assert verify(client, "free_money", "tok-zzzzzzzzzz").status_code == 400


def test_paid_minutes_spent_after_free(ctx):
    client, play, _ = ctx
    play.products["tok-dddddddddd"] = inapp()
    verify(client, "dub_laj_topup_50", "tok-dddddddddd")
    r = client.post("/api/wallet/consume", json={"minutes": 15, "job_id": "job-1"})
    assert r.json()["free_used"] == 10 and r.json()["paid_used"] == 5 and r.json()["paid_minutes"] == 45
