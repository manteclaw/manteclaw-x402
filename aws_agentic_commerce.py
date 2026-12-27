"""AWS Marketplace Agentic Commerce scheme for the Manteclaw x402 service.

Added Nov 23, 2026, mirroring the parked Coinbase CDP build pattern in
server-v5.py: everything here is DORMANT unless server-v5.py calls
install_aws_scheme(), which it does only when the AWS_SCHEME_ENABLED
environment variable is set. With the flag unset this module is never
imported and the crypto x402 surface is byte-for-byte untouched.

What it does when enabled (AWS Marketplace Agentic Commerce, scope doc:
~/workspace/goals/increase-my-income/files/aws-agentic-commerce-scope.md):

* Serves our EC P-256 quote-signing public key as JWKS at
  /.well-known/jwks.json (written into the .well-known directory the app
  already mounts, plus an explicit route for good measure).
* For routes with a configured product_id (see aws-products.json), merges
  an AWS payment option into the crypto 402: an accepts entry on network
  aws:base, scheme exact, asset iso4217:USD, carrying
  extra.quoteToken = a JWT quote signed with our key (iss = this
  endpoint, aud = aws:marketplace, settlement.product_id = the route's
  product, price in USD from the live price map, short expiration).
  Routes whose product_id is still null are NEVER quoted (clean refusal:
  the crypto 402 goes out unchanged).
* Verifies AWS Marketplace payment tokens locally on the retry
  (PAYMENT-SIGNATURE header), records each payment in a persistent
  on-disk replay store (accept each payment only once, restarts do not
  reopen replay), then flags the request scope so the crypto
  middleware lets it through. Settlement on our side is a no-op -
  AWS captured the payment.
* Binding verification is fail-closed (Dec 27, 2026): a token is
  accepted only if its signature verifies under a configured key
  (kid-matched), iss/aud match the configured AWS issuer/audience,
  exp/iat are present and sane, and its claims bind to THIS route:
  product_id == the route's configured product, amount == the
  route's price (USD), and resource == this resource URL (or an
  embedded quote token we signed for exactly that product/amount/
  resource). A token minted for another product, price, resource or
  seller, or one carrying no binding claims at all, is refused.
  DPoP, when present or when the token carries cnf, must be a
  validly signed proof bound to method+URL with a fresh single-use
  jti/nonce (and matching cnf.jkt). Until the real AWS token claim
  schema is confirmed against a live token and
  AWS_MARKETPLACE_ISSUER / AWS_MARKETPLACE_AUDIENCE are configured
  from AWS's docs, install_aws_scheme() refuses to install: the
  scheme stays unshipped/gated rather than accepting on signature
  alone.
* On success, sets the PAYMENT-RESPONSE header to the AWS Marketplace
  payment ID and logs it for disbursement reconciliation.
* An unpaid HEAD request to a configured route gets the 402 quote and
  never executes the paid handler.

Package integration: the fiat-extension-for-x402 PyPI package
(ExactAgenticCommerceServerScheme / facilitator-side verifier) is wired
through the two adapter functions register_aws_scheme() and
_package_verifier() below - the ONLY places that touch the package - so
the rest of the module is package-independent and unit-testable offline.
If the package is not importable, token verification falls back to local
JWKS verification against a configured key set (env
AWS_MARKETPLACE_JWKS_FILE, a JWKS JSON file with the token issuer's
public keys); in production that key set is AWS Marketplace's, in tests
it is a locally minted test key. Verification is always cryptographic -
there is no mode that accepts an unverifiable token.
"""

import base64
import hashlib
import json
import os
import re
import sys
import threading
import time
from decimal import Decimal, InvalidOperation

import jwt  # PyJWT
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

AWS_NETWORK = "aws:base"
AWS_SCHEME = "exact"
AWS_ASSET = "iso4217:USD"
AWS_AUDIENCE = "aws:marketplace"
QUOTE_TTL_SECONDS = int(os.environ.get("AWS_QUOTE_TTL_SECONDS", "900"))
MAX_QUOTE_TTL_SECONDS = 30 * 24 * 3600  # AWS cap: quote validity <= 30 days

_HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_KEY_PATH = os.environ.get(
    "AWS_QUOTE_KEY_PATH", os.path.join(_HERE, "aws-quote-key.pem"))
DEFAULT_MAP_PATH = os.environ.get(
    "AWS_PRODUCTS_MAP", os.path.join(_HERE, "aws-products.json"))
DEFAULT_REPLAY_PATH = os.environ.get(
    "AWS_REPLAY_STORE_PATH", os.path.join(_HERE, "aws-replay-store.json"))


def _log(msg):
    print(f"[aws] {msg}", file=sys.stderr)


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class ProductNotConfigured(Exception):
    """Raised when a quote is requested for a route with no product_id."""


# ---------------------------------------------------------------------------
# Quote signing key + JWKS
# ---------------------------------------------------------------------------

class QuoteSigner:
    """EC P-256 quote-signing key. The private key never leaves the
    key file (chmod 600); only the public JWK is exposed."""

    def __init__(self, key_path=DEFAULT_KEY_PATH):
        if os.stat(key_path).st_mode & 0o077:
            raise ValueError(
                "quote key file is group/world-accessible; "
                "chmod 600 it before enabling the AWS scheme")
        with open(key_path, "rb") as fh:
            self._key = serialization.load_pem_private_key(
                fh.read(), password=None)
        if not isinstance(self._key, ec.EllipticCurvePrivateKey):
            raise ValueError("quote key is not an EC key")
        if self._key.curve.name != "secp256r1":
            raise ValueError("quote key is not P-256")
        pub = self._key.public_key().public_numbers()
        self._jwk = {
            "kty": "EC",
            "crv": "P-256",
            "x": _b64u(pub.x.to_bytes(32, "big")),
            "y": _b64u(pub.y.to_bytes(32, "big")),
            "use": "sig",
            "alg": "ES256",
        }
        # Stable kid: RFC 7638 JWK thumbprint of the public key.
        thumb_input = json.dumps(
            {k: self._jwk[k] for k in ("crv", "kty", "x", "y")},
            separators=(",", ":"), sort_keys=True).encode()
        self.kid = _b64u(hashlib.sha256(thumb_input).digest())
        self._jwk["kid"] = self.kid

    def jwks_document(self):
        return {"keys": [dict(self._jwk)]}

    def sign_quote(self, claims):
        return jwt.encode(
            claims, self._key, algorithm="ES256",
            headers={"kid": self.kid})

    def verify_quote(self, token, *, issuer):
        """Verify a quote token WE issued; returns claims or raises.
        Used to bind an AWS payment token that references our quote
        back to the exact product/amount/resource we quoted."""
        header = jwt.get_unverified_header(token)
        if header.get("kid") != self.kid or header.get("alg") != "ES256":
            raise ValueError("quote token kid/alg mismatch")
        return jwt.decode(
            token, self._key.public_key(), algorithms=["ES256"],
            audience=AWS_AUDIENCE, issuer=issuer,
            options={"require": ["exp", "iat", "iss", "aud"]})


# ---------------------------------------------------------------------------
# Route -> product_id map (config-driven; fill the map, no code change)
# ---------------------------------------------------------------------------

class ProductMap:
    """Loads aws-products.json: {"routes": {"GET /path/{param}":
    {"product_id": str|null, "price_usd": number}}}."""

    def __init__(self, map_path=DEFAULT_MAP_PATH):
        with open(map_path) as fh:
            doc = json.load(fh)
        self.routes = doc.get("routes", {})
        self._matchers = []
        for key, entry in self.routes.items():
            method, _, template = key.partition(" ")
            pattern = ""
            for part in template.strip("/").split("/"):
                if part.startswith("{") and part.endswith("}"):
                    pattern += r"/[^/]+"
                else:
                    pattern += "/" + re.escape(part)
            self._matchers.append(
                (method.upper(), re.compile("^" + pattern + "$"), entry))

    def lookup(self, method, path):
        """Return the map entry for a concrete request path, or None."""
        for m, rx, entry in self._matchers:
            if m == method.upper() and rx.match(path):
                return entry
        return None

    def __len__(self):
        return len(self.routes)


# ---------------------------------------------------------------------------
# Persistent replay store (payments + DPoP nonces), on disk, atomic writes
# ---------------------------------------------------------------------------

class ReplayStore:
    """Accept-each-payment-only-once store. JSON file on disk so a
    restart does not reopen replay; writes are tmp-file + rename."""

    def __init__(self, path=DEFAULT_REPLAY_PATH):
        self._path = path
        self._lock = threading.Lock()
        self._data = {"payments": {}, "nonces": {}}
        if os.path.exists(path):
            # Fail-closed (Dec 27, 2026): a corrupt/unreadable replay
            # store must NOT silently start empty -- that reopens
            # replay of every previously accepted payment. Raising
            # here makes install_aws_scheme refuse to install (the
            # crypto service is unaffected; AWS stays gated).
            with open(path) as fh:
                loaded = json.load(fh)
            if not isinstance(loaded, dict) or not isinstance(
                    loaded.get("payments", {}), dict) or not isinstance(
                    loaded.get("nonces", {}), dict):
                raise ValueError(
                    "replay store is corrupt; refusing to start "
                    "with an empty replay ledger")
            self._data.update(loaded)

    def _save_locked(self):
        tmp = self._path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self._data, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self._path)

    def seen_payment(self, payment_id):
        with self._lock:
            return payment_id in self._data["payments"]

    def record_payment(self, payment_id, meta=None):
        """Record a payment. Returns False if it was already recorded
        (replay), True if this is the first acceptance."""
        with self._lock:
            if payment_id in self._data["payments"]:
                return False
            record = {"ts": int(time.time())}
            if meta:
                record.update(meta)
            self._data["payments"][payment_id] = record
            try:
                self._save_locked()
            except Exception:
                # Never accept a payment we cannot durably record:
                # roll back and let the caller reject (fail-closed).
                del self._data["payments"][payment_id]
                raise
            return True

    def check_and_record_nonce(self, nonce):
        """DPoP nonce: True if fresh (and now recorded), False if seen."""
        with self._lock:
            if nonce in self._data["nonces"]:
                return False
            self._data["nonces"][nonce] = int(time.time())
            try:
                self._save_locked()
            except Exception:
                del self._data["nonces"][nonce]
                raise
            return True


# ---------------------------------------------------------------------------
# Quote construction
# ---------------------------------------------------------------------------

def build_quote_claims(entry, resource_url, issuer, now=None):
    product_id = entry.get("product_id")
    if not product_id:
        raise ProductNotConfigured(
            "route has no product_id configured; refusing to quote")
    now = int(now if now is not None else time.time())
    ttl = min(QUOTE_TTL_SECONDS, MAX_QUOTE_TTL_SECONDS)
    return {
        "iss": issuer,
        "aud": AWS_AUDIENCE,
        "jti": _b64u(os.urandom(18)),
        "iat": now,
        "exp": now + ttl,
        "scheme": AWS_SCHEME,
        "network": AWS_NETWORK,
        "asset": AWS_ASSET,
        "currency": "USD",
        "amount": f"{float(entry['price_usd']):.2f}",
        "resource": resource_url,
        "settlement": {"product_id": product_id},
    }


def build_accepts_entry(entry, resource_url, issuer, signer):
    """The aws:base entry for a 402 accepts array, with the signed
    quote in extra.quoteToken. Raises ProductNotConfigured for a route
    whose product_id is null."""
    claims = build_quote_claims(entry, resource_url, issuer)
    return {
        "scheme": AWS_SCHEME,
        "network": AWS_NETWORK,
        "asset": AWS_ASSET,
        "amount": claims["amount"],
        "payTo": claims["settlement"]["product_id"],
        "maxTimeoutSeconds": claims["exp"] - claims["iat"],
        "extra": {"quoteToken": signer.sign_quote(claims)},
    }


# ---------------------------------------------------------------------------
# Payment-token verification (package adapter + local JWKS verification)
# ---------------------------------------------------------------------------

def _package_verifier():
    """Return the fiat-extension-for-x402 verifier if the package is
    importable, else None. One of only two package touchpoints."""
    try:
        import fiat_extension_for_x402 as pkg
    except Exception:
        return None
    for name in ("AgenticCommerceVerifier",
                 "ExactAgenticCommerceFacilitatorScheme"):
        cls = getattr(pkg, name, None)
        if cls is not None:
            try:
                return cls()
            except Exception as exc:
                _log(f"package verifier {name} not constructible: {exc}")
    return None


def _jwk_to_ec_key(jwk):
    from cryptography.hazmat.primitives.asymmetric.ec import (
        SECP256R1, SECP384R1, SECP521R1, EllipticCurvePublicNumbers)

    def dec(value):
        return int.from_bytes(
            base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)),
            "big")

    curve = {"P-256": SECP256R1(), "P-384": SECP384R1(),
             "P-521": SECP521R1()}[jwk["crv"]]
    return EllipticCurvePublicNumbers(
        dec(jwk["x"]), dec(jwk["y"]), curve).public_key()


def _claim(claims, *names):
    """First present claim among dotted/plain alias names."""
    for name in names:
        cur = claims
        for part in name.split("."):
            if not isinstance(cur, dict) or part not in cur:
                cur = None
                break
            cur = cur[part]
        if cur is not None:
            return cur
    return None


def _amount_matches(value, expected_usd):
    try:
        return Decimal(str(value)).quantize(Decimal("0.01")) == \
            Decimal(str(expected_usd)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return False


class PaymentTokenVerifier:
    """Verifies AWS Marketplace payment tokens AND their binding.

    Order: (1) the fiat-extension-for-x402 package verifier when the
    package is installed -- authoritative, no silent downgrade to
    local JWKS if it rejects; (2) local JWKS verification against
    the key set in AWS_MARKETPLACE_JWKS_FILE, kid-matched, with
    iss/aud pinned to the configured issuer/audience. Either way
    the resulting claims must then bind to the expected
    product/amount/resource (see _check_binding) or the token is
    refused. Signature-only acceptance is not a mode.
    """

    def __init__(self, jwks_file=None, package_verifier=None,
                 issuer=None, audience=None):
        self._package = (package_verifier if package_verifier is not None
                         else _package_verifier())
        self.issuer = issuer or os.environ.get("AWS_MARKETPLACE_ISSUER")
        self.audience = (audience
                         or os.environ.get("AWS_MARKETPLACE_AUDIENCE"))
        self._keys = []
        jwks_file = jwks_file or os.environ.get("AWS_MARKETPLACE_JWKS_FILE")
        if jwks_file and os.path.exists(jwks_file):
            with open(jwks_file) as fh:
                doc = json.load(fh)
            for jwk in doc.get("keys", []):
                self._keys.append((jwk.get("kid"), _jwk_to_ec_key(jwk)))

    @property
    def package_backed(self):
        return self._package is not None

    @property
    def configured(self):
        """True only if tokens can actually be verified AND bound:
        a verification source plus pinned issuer/audience."""
        return bool((self._package is not None or self._keys)
                    and self.issuer and self.audience)

    def verify(self, token, *, expected_product_id, expected_amount_usd,
               expected_resource, quote_verifier=None):
        """Return claims with '_payment_id', or raise ValueError.

        expected_* are this route's configured product, price and
        resource URL; a token that does not bind to all three (via
        its own claims, or via an embedded quote we signed for
        exactly them) is refused."""
        if not self.issuer or not self.audience:
            raise ValueError(
                "AWS token issuer/audience not configured "
                "(AWS_MARKETPLACE_ISSUER/AUDIENCE); refusing to "
                "accept tokens on signature alone")
        if self._package is not None:
            claims = self._package_verify(token)
            if claims is None:
                raise ValueError(
                    "package verifier rejected the payment token")
            # Package output is claims, not a blank cheque: pin
            # iss/aud and expiry ourselves before binding.
            self._check_iss_aud_exp(claims)
        else:
            claims = self._jwks_verify(token)
        pid = (claims.get("payment_id") or claims.get("paymentId")
               or claims.get("jti"))
        if not pid:
            raise ValueError("payment token carries no payment id")
        self._check_binding(
            claims, expected_product_id=expected_product_id,
            expected_amount_usd=expected_amount_usd,
            expected_resource=expected_resource,
            quote_verifier=quote_verifier)
        claims["_payment_id"] = pid
        return claims

    def _check_iss_aud_exp(self, claims):
        if claims.get("iss") != self.issuer:
            raise ValueError("payment token issuer mismatch")
        aud = claims.get("aud")
        auds = aud if isinstance(aud, (list, tuple)) else [aud]
        if self.audience not in auds:
            raise ValueError("payment token audience mismatch")
        now = int(time.time())
        exp, iat = claims.get("exp"), claims.get("iat")
        if not isinstance(exp, (int, float)) or exp <= now:
            raise ValueError("payment token expired or has no exp")
        if not isinstance(iat, (int, float)) or iat > now + 300:
            raise ValueError("payment token has no sane iat")

    def _check_binding(self, claims, *, expected_product_id,
                       expected_amount_usd, expected_resource,
                       quote_verifier):
        product = _claim(claims, "settlement.product_id", "product_id",
                         "productId", "settlement.productId")
        amount = _claim(claims, "amount", "price",
                        "settlement.amount", "settlement.price")
        resource = _claim(claims, "resource", "resource_url",
                          "resourceUrl")
        currency = _claim(claims, "currency", "asset",
                          "settlement.currency")
        if currency is not None and str(currency) not in (
                "USD", AWS_ASSET):
            raise ValueError("payment token currency mismatch")
        scheme = _claim(claims, "scheme")
        network = _claim(claims, "network")
        if scheme is not None and scheme != AWS_SCHEME:
            raise ValueError("payment token scheme mismatch")
        if network is not None and network != AWS_NETWORK:
            raise ValueError("payment token network mismatch")
        if (product is not None and amount is not None
                and resource is not None):
            if str(product) != str(expected_product_id):
                raise ValueError(
                    "payment token product does not match this route")
            if not _amount_matches(amount, expected_amount_usd):
                raise ValueError(
                    "payment token amount does not match this route")
            if str(resource) != expected_resource:
                raise ValueError(
                    "payment token resource does not match this route")
            return
        # Alternative binding: the token references the quote WE
        # signed for this exact product/amount/resource.
        quote = _claim(claims, "quoteToken", "quote_token", "quote")
        if quote and quote_verifier is not None:
            q = quote_verifier(quote)  # raises on any mismatch
            if (str(_claim(q, "settlement.product_id"))
                    != str(expected_product_id)
                    or not _amount_matches(q.get("amount"),
                                           expected_amount_usd)
                    or q.get("resource") != expected_resource):
                raise ValueError(
                    "quoted product/amount/resource do not match "
                    "this route")
            return
        raise ValueError(
            "payment token carries no verifiable binding to this "
            "route (need product_id + amount + resource claims, or "
            "an embedded quote token we issued); refusing")

    def _jwks_verify(self, token):
        if not self._keys:
            raise ValueError(
                "no payment-token verification keys configured "
                "(fiat-extension-for-x402 not installed and "
                "AWS_MARKETPLACE_JWKS_FILE not set)")
        header = jwt.get_unverified_header(token)
        kid, alg = header.get("kid"), header.get("alg")
        if alg not in ("ES256", "ES384", "ES512"):
            raise ValueError(f"payment token alg {alg!r} not allowed")
        if not kid:
            raise ValueError("payment token carries no kid")
        keys = [k for k_kid, k in self._keys if k_kid == kid]
        if not keys:
            raise ValueError("payment token kid not in configured JWKS")
        last_exc = None
        for key in keys:
            try:
                return jwt.decode(
                    token, key, algorithms=[alg],
                    audience=self.audience, issuer=self.issuer,
                    options={"require": ["exp", "iat", "iss", "aud"]})
            except Exception as exc:
                last_exc = exc
        raise ValueError(f"payment token verification failed: {last_exc}")

    def _package_verify(self, token):
        verify = getattr(self._package, "verify", None)
        if verify is None:
            return None
        try:
            result = verify(token)
        except TypeError:
            try:
                result = verify(payload=token)
            except Exception:
                return None
        except Exception:
            return None
        if isinstance(result, dict):
            return dict(result)
        return None


# ---------------------------------------------------------------------------
# Package scheme registration (second and last package touchpoint)
# ---------------------------------------------------------------------------

def register_aws_scheme(resource_server):
    """Register ExactAgenticCommerceServerScheme on aws:base with the
    x402 resource server, when the fiat package is available. Returns
    True on success; logs and returns False otherwise (never raises -
    a broken AWS setup must not kill the crypto service)."""
    try:
        import fiat_extension_for_x402 as pkg
        scheme_cls = getattr(pkg, "ExactAgenticCommerceServerScheme", None)
        if scheme_cls is None:
            _log("fiat-extension-for-x402 has no "
                 "ExactAgenticCommerceServerScheme; scheme not registered")
            return False
        resource_server.register(network=AWS_NETWORK, server=scheme_cls())
        _log("registered ExactAgenticCommerceServerScheme on aws:base")
        return True
    except Exception as exc:
        _log(f"AWS scheme registration skipped: {exc}")
        return False


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

def _json_402(terms, error=None):
    from fastapi.responses import JSONResponse

    body = dict(terms)
    if error:
        body["error"] = error
    header = base64.b64encode(json.dumps(terms).encode()).decode()
    return JSONResponse(
        content=body, status_code=402,
        headers={"payment-required": header})


def _jwk_thumbprint(jwk):
    """RFC 7638 thumbprint for EC/RSA/OKP public JWKs."""
    required = {"EC": ("crv", "kty", "x", "y"),
                "RSA": ("e", "kty", "n"),
                "OKP": ("crv", "kty", "x")}.get(jwk.get("kty"))
    if not required or any(k not in jwk for k in required):
        raise ValueError("dpop jwk missing thumbprint members")
    blob = json.dumps({k: jwk[k] for k in required},
                      separators=(",", ":"), sort_keys=True).encode()
    return _b64u(hashlib.sha256(blob).digest())


def verify_dpop(proof_token, *, method, url, cnf_jkt=None):
    """Verify a DPoP proof (RFC 9449 shape); returns its single-use
    id (jti, else nonce) for the replay store. Raises ValueError.

    The proof must be signed by the key in its jwk header, bound to
    this method+URL, fresh, and -- when the payment token carries
    cnf.jkt -- made by exactly that key. An unsigned/forged proof
    (the previous decode-without-verification) is refused."""
    header = jwt.get_unverified_header(proof_token)
    if header.get("typ") not in ("dpop+jwt", "dpop"):
        raise ValueError("dpop proof typ mismatch")
    jwk = header.get("jwk")
    if not isinstance(jwk, dict) or "d" in jwk:
        raise ValueError("dpop proof carries no public jwk")
    alg = header.get("alg")
    if alg not in ("ES256", "ES384", "ES512", "RS256", "PS256",
                   "EdDSA"):
        raise ValueError(f"dpop alg {alg!r} not allowed")
    if cnf_jkt and _jwk_thumbprint(jwk) != cnf_jkt:
        raise ValueError("dpop key does not match token cnf.jkt")
    key = jwt.PyJWK(jwk, algorithm=alg).key
    proof = jwt.decode(
        proof_token, key, algorithms=[alg],
        options={"require": ["htm", "htu", "iat"],
                 "verify_aud": False})
    if str(proof.get("htm", "")).upper() != method.upper():
        raise ValueError("dpop htm mismatch")
    if proof.get("htu") != url:
        raise ValueError("dpop htu mismatch")
    if abs(int(time.time()) - int(proof["iat"])) > 300:
        raise ValueError("dpop proof stale")
    proof_id = proof.get("jti") or proof.get("nonce")
    if not proof_id:
        raise ValueError("dpop proof carries no jti/nonce")
    return str(proof_id)


def _looks_like_jwt(token):
    """AWS payment tokens are JWTs; crypto x402 PAYMENT-SIGNATURE
    values are base64 JSON (no dots). Only JWT-shaped values enter
    the AWS path -- anything else is the crypto middleware's."""
    parts = token.split(".")
    return len(parts) == 3 and all(parts)


class AwsAgenticCommerceMiddleware:
    """Pure-ASGI middleware: merges AWS quotes into 402s for
    configured routes and verifies AWS payment tokens before the
    crypto middleware runs."""

    def __init__(self, app, *, product_map, signer, verifier,
                 replay_store, public_origin):
        self.app = app
        self.product_map = product_map
        self.signer = signer
        self.verifier = verifier
        self.replay_store = replay_store
        self.public_origin = public_origin.rstrip("/")
        self._rate_lock = threading.Lock()
        self._rate_window = []  # timestamps of AWS-paid requests (1 min)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        from starlette.requests import Request

        request = Request(scope, receive)
        # HEAD carries the payment config of its GET route (server-v5
        # registers HEAD twins of every paid GET), so match the map
        # under GET for HEAD requests.
        lookup_method = ("GET" if request.method == "HEAD"
                         else request.method)
        entry = self.product_map.lookup(lookup_method,
                                        request.url.path)
        if entry is None:
            await self.app(scope, receive, send)
            return

        resource_url = self.public_origin + request.url.path
        payment_token = request.headers.get("payment-signature")

        if payment_token and not _looks_like_jwt(payment_token):
            # Crypto x402 payment: not ours; pass through untouched
            # (previously this was rejected as a bad AWS token).
            await self.app(scope, receive, send)
            return
        if payment_token:
            await self._handle_paid(scope, receive, send, request,
                                    entry, payment_token, resource_url)
            return

        if request.method == "HEAD":
            # An unpaid HEAD must never execute a paid route: answer
            # with the quote (or, for an unconfigured route, a bare
            # 402) without calling the app.
            terms = self._base_terms(request)
            if entry.get("product_id"):
                terms["accepts"].append(build_accepts_entry(
                    entry, resource_url, self.public_origin,
                    self.signer))
            response = _json_402(terms)
            await response(scope, receive, send)
            return

        # Unpaid: run the app (crypto middleware answers 402), then
        # merge the AWS accepts entry into that 402 for configured
        # routes. Unconfigured routes pass through untouched.
        if not entry.get("product_id"):
            await self.app(scope, receive, send)
            return
        captured = {}

        async def send_capture(message):
            if message["type"] == "http.response.start":
                captured["start"] = message
                return
            if message["type"] == "http.response.body":
                captured.setdefault("body", b"")
                captured["body"] += message.get("body", b"")
                if not message.get("more_body", False):
                    await self._send_merged(captured, entry,
                                            resource_url, send)
                return
            await send(message)

        await self.app(scope, receive, send_capture)

    def _base_terms(self, request):
        return {
            "x402Version": 2,
            "resource": {
                "url": self.public_origin + request.url.path,
                "mimeType": "application/json",
            },
            "accepts": [],
        }

    async def _send_merged(self, captured, entry, resource_url, send):
        start = captured["start"]
        body = captured.get("body", b"")
        if start["status"] != 402:
            await send(start)
            await send({"type": "http.response.body", "body": body})
            return
        headers = {k.decode().lower(): v.decode()
                   for k, v in start.get("headers", [])}
        terms = None
        if "payment-required" in headers:
            try:
                terms = json.loads(base64.b64decode(
                    headers["payment-required"]))
            except Exception:
                terms = None
        if terms is None and body.strip() not in (b"", b"{}"):
            try:
                terms = json.loads(body)
            except Exception:
                terms = None
        if not isinstance(terms, dict) or "accepts" not in terms:
            await send(start)
            await send({"type": "http.response.body", "body": body})
            return
        terms = dict(terms)
        terms["accepts"] = list(terms["accepts"]) + [
            build_accepts_entry(entry, resource_url, self.public_origin,
                                self.signer)]
        new_body = json.dumps(terms).encode()
        new_header = base64.b64encode(new_body).decode()
        raw_headers = [
            (k, v) for k, v in start.get("headers", [])
            if k.decode().lower() not in (
                "content-length", "payment-required", "content-type")
        ]
        raw_headers.append((b"payment-required", new_header.encode()))
        raw_headers.append((b"content-type", b"application/json"))
        raw_headers.append((b"content-length",
                            str(len(new_body)).encode()))
        start = dict(start)
        start["headers"] = raw_headers
        await send(start)
        await send({"type": "http.response.body", "body": new_body})

    async def _handle_paid(self, scope, receive, send, request, entry,
                           payment_token, resource_url):
        terms = self._base_terms(request)
        if entry.get("product_id"):
            terms["accepts"].append(build_accepts_entry(
                entry, resource_url, self.public_origin, self.signer))

        async def reject(error):
            response = _json_402(terms, error=error)
            await response(scope, receive, send)

        if not entry.get("product_id"):
            # Fail-closed: no configured product = nothing an AWS
            # token could legitimately have paid for on this route.
            await reject("route not configured for AWS payment")
            return

        try:
            claims = self.verifier.verify(
                payment_token,
                expected_product_id=entry["product_id"],
                expected_amount_usd=entry["price_usd"],
                expected_resource=resource_url,
                quote_verifier=lambda q: self.signer.verify_quote(
                    q, issuer=self.public_origin))
        except Exception as exc:
            await reject(f"payment verification failed: {exc}")
            return

        # DPoP: required when the token is sender-constrained
        # (cnf.jkt); verified properly whenever presented. Checked
        # AFTER token verification so cnf is trustworthy, and the
        # proof id is single-use in the replay store.
        cnf_jkt = _claim(claims, "cnf.jkt")
        dpop = request.headers.get("dpop")
        if cnf_jkt and not dpop:
            await reject("dpop proof required by payment token cnf")
            return
        if dpop:
            try:
                proof_id = verify_dpop(
                    dpop, method=request.method, url=resource_url,
                    cnf_jkt=cnf_jkt)
            except Exception as exc:
                await reject(f"invalid dpop proof: {exc}")
                return
            try:
                fresh = self.replay_store.check_and_record_nonce(
                    "dpop:" + proof_id)
            except Exception as exc:
                await reject(f"replay store unavailable: {exc}")
                return
            if not fresh:
                await reject("dpop proof replay")
                return

        payment_id = claims["_payment_id"]
        if not self._throttle_ok():
            await reject("rate limited")
            return
        try:
            recorded = self.replay_store.record_payment(
                payment_id, {"path": request.url.path,
                             "product_id": entry["product_id"]})
        except Exception as exc:
            await reject(f"replay store unavailable: {exc}")
            return
        if not recorded:
            await reject("payment already used")
            return

        # Flag the scope: server-v5's x402 middleware checks this and
        # lets the request through to the handler (settlement is a
        # no-op on our side; AWS captured the payment).
        scope["aws_payment_verified"] = True
        scope["aws_payment_id"] = payment_id

        async def send_with_payment_response(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"payment-response",
                                str(payment_id).encode()))
                message = dict(message)
                message["headers"] = headers
            await send(message)

        _log(f"AWS payment accepted: id={payment_id} "
             f"path={request.url.path}")
        await self.app(scope, receive, send_with_payment_response)

    def _throttle_ok(self):
        now = time.time()
        with self._rate_lock:
            self._rate_window = [
                t for t in self._rate_window if now - t < 60]
            if len(self._rate_window) >= 300:
                return False
            self._rate_window.append(now)
            return True


# ---------------------------------------------------------------------------
# Install (called from server-v5.py only when AWS_SCHEME_ENABLED is set)
# ---------------------------------------------------------------------------

def install_aws_scheme(app, *, public_origin, well_known_dir=None,
                       resource_server=None, key_path=None,
                       map_path=None, replay_path=None):
    """Wire the AWS scheme into the FastAPI app. Returns True on
    success; on any failure logs and returns False - a broken AWS
    setup must never take the crypto service down (CDP precedent)."""
    try:
        signer = QuoteSigner(key_path or DEFAULT_KEY_PATH)
        product_map = ProductMap(map_path or DEFAULT_MAP_PATH)
        replay_store = ReplayStore(replay_path or DEFAULT_REPLAY_PATH)
        verifier = PaymentTokenVerifier()
        # Gate (Dec 27, 2026): keep the scheme unshipped until it
        # can verify binding, not just signatures -- a configured
        # product to sell, a verification source, and pinned AWS
        # issuer/audience from AWS's docs. Any missing piece means
        # refuse to install (crypto service unaffected).
        configured = sum(
            1 for e in product_map.routes.values() if e.get("product_id"))
        if configured == 0:
            raise ValueError(
                "no route has a product_id configured; AWS scheme "
                "stays gated/unshipped")
        if not verifier.configured:
            raise ValueError(
                "AWS token verification not fully configured "
                "(need fiat-extension-for-x402 or "
                "AWS_MARKETPLACE_JWKS_FILE, plus "
                "AWS_MARKETPLACE_ISSUER and "
                "AWS_MARKETPLACE_AUDIENCE); AWS scheme stays "
                "gated/unshipped")

        jwks = signer.jwks_document()
        jwks_json = json.dumps(jwks)
        if len(jwks_json.encode()) > 5 * 1024:
            raise ValueError("JWKS document exceeds the 5 KB AWS limit")

        # Serve the JWKS two ways: an explicit route (registered here)
        # and the static file the app's existing /.well-known mount
        # serves (the mount shadows later routes, so the file is the
        # reliable path in the real app).
        from fastapi.responses import JSONResponse

        @app.get("/.well-known/jwks.json", include_in_schema=False)
        async def jwks_route():
            return JSONResponse(jwks)

        if well_known_dir and os.path.isdir(well_known_dir):
            with open(os.path.join(well_known_dir, "jwks.json"),
                      "w") as fh:
                fh.write(jwks_json)

        app.add_middleware(
            AwsAgenticCommerceMiddleware,
            product_map=product_map, signer=signer, verifier=verifier,
            replay_store=replay_store, public_origin=public_origin)

        if resource_server is not None:
            register_aws_scheme(resource_server)

        _log(f"Agentic Commerce scheme enabled: "
             f"{len(product_map)} routes in map, {configured} with a "
             f"product_id, kid={signer.kid}, token verification "
             f"{'package-backed' if verifier.package_backed else 'local JWKS'}")
        return True
    except Exception as exc:
        _log(f"Agentic Commerce disabled (init failed): {exc}")
        return False
