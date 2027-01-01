import sys, os, json, base64
sys.path.insert(0, "."); sys.path.insert(0, "consolidated")
import receipts
def test_offer_terms_join():
    t,h = receipts.offer_terms_hash(resource="/x",network="solana",asset="USDC",pay_to="P",amount="75000",intro_offer="first100_50pct",offer_nonce="ab"*16)
    assert t["amount"]=="75000" and t["asset"]=="USDC" and t["introOffer"] and t["nonce"]
def test_src():
    assert receipts.normalize_src("cogdepot")=="cogdepot"
    assert receipts.normalize_src("evil")=="unknown"
def test_pin():
    import signed_offers
    doc={"verificationMethod":[{"id":signed_offers.KID,"publicKeyJwk":{"x":"abc"}}],"assertionMethod":[signed_offers.KID]}
    # signer absent in test env -> jwk pin compare path
    ok,_=signed_offers.verify_key_pin(doc,pinned_jwk={"x":"abc"})
    assert ok or signed_offers._load() is not None
    ok2,r=signed_offers.verify_key_pin(doc,pinned_jwk={"x":"zzz"})
    assert not ok2
    ok3,_=signed_offers.verify_key_pin({"verificationMethod":[],"assertionMethod":[]})
    assert not ok3
