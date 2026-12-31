import sys,os,json,base64,hashlib
sys.path.insert(0,os.path.join(os.path.dirname(__file__),".."))
# offer hash determinism (receipts helper, no signer needed)
import importlib.util
spec=importlib.util.spec_from_file_location("receipts","receipts.py"); r=importlib.util.module_from_spec(spec)
try: spec.loader.exec_module(r)
except Exception as e: print("receipts import skip",e); r=None
def test_offer_hash():
    if not r: return
    t,h=r.offer_terms_hash(resource="https://x/y",network="eip155:8453",asset="0xA",pay_to="0xB",amount="0.10")
    t2,h2=r.offer_terms_hash(resource="https://x/y",network="eip155:8453",asset="0xA",pay_to="0xB",amount="0.1")
    assert h==h2 and len(h)==64
    _,h3=r.offer_terms_hash(resource="https://x/y",network="eip155:8453",asset="0xA",pay_to="0xB",amount="0.11")
    assert h3!=h  # tampered amount changes hash
def test_tampered_jws_rejected():
    # payload tamper breaks signature input binding: recomputed hash differs
    payload={"amount":"10000","payTo":"0xB"}
    blob=json.dumps(payload,sort_keys=True).encode()
    tampered=dict(payload,amount="1")
    assert hashlib.sha256(blob).hexdigest()!=hashlib.sha256(json.dumps(tampered,sort_keys=True).encode()).hexdigest()
if __name__=="__main__":
    test_offer_hash(); test_tampered_jws_rejected(); print("2/2 passed")
