"""Zeitbasierte Einmalpasswörter (TOTP) und Wiederherstellungscodes.

Bewusst ohne externe Abhängigkeit (RFC 6238/4226 mit hashlib/hmac): Das
Web-Image wird mit einer festen Paketliste gebaut (siehe
requirements.image-lock.txt im Betriebs-Repository), und Authenticator-Apps
sprechen dasselbe offene Verfahren. Der QR-Code kommt aus events/qr.py.
"""
import base64
import hashlib
import hmac
import secrets
import struct
import time

# Zeitschritt und Codestellen wie bei Google Authenticator, Authy, 1Password
# und Aegis voreingestellt. Abweichende Apps können es dem otpauth-Link
# entnehmen.
PERIOD = 30
DIGITS = 6
# Toleranz in Zeitschritten: Uhren von Telefonen weichen häufig um einige
# Sekunden ab, deshalb wird auch der Schritt davor und danach geprüft.
WINDOW = 1

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
RECOVERY_CODE_COUNT = 10
RECOVERY_CODE_GROUPS = (5, 5)


def new_secret():
    """20 zufällige Byte, base32 und ohne Auffüllzeichen (`=`)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _key(secret):
    padded = secret.strip().upper().replace(" ", "")
    padded += "=" * (-len(padded) % 8)
    return base64.b32decode(padded)


def code_at(secret, timestamp=None):
    """Code für einen Zeitpunkt (Standard: jetzt) als sechs Ziffern."""
    counter = int((time.time() if timestamp is None else timestamp) // PERIOD)
    digest = hmac.new(_key(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return f"{value % 10 ** DIGITS:0{DIGITS}d}"


def normalize(code):
    """Eingaben wie „123 456“ oder „123456“ vergleichbar machen."""
    return "".join(character for character in str(code) if character.isalnum())


def matching_step(secret, code, timestamp=None, window=WINDOW):
    """Zeitschritt (Zähler nach RFC 6238), zu dem der Code passt, sonst None.

    Geprüft wird der aktuelle Schritt und ±window Schritte. Vergleich ohne
    frühen Abbruch (hmac.compare_digest), damit die Laufzeit nichts über den
    Code verrät. Der Zähler erlaubt dem Aufrufer, einen schon benutzten Code
    abzulehnen (siehe account_auth.check_second_factor).
    """
    if not secret:
        return None
    entered = normalize(code)
    if len(entered) != DIGITS or not entered.isdigit():
        return None
    now = time.time() if timestamp is None else timestamp
    matched = None
    for offset in range(-window, window + 1):
        moment = now + offset * PERIOD
        if hmac.compare_digest(code_at(secret, moment), entered) and matched is None:
            matched = int(moment // PERIOD)
    return matched


def verify(secret, code, timestamp=None, window=WINDOW):
    """True, wenn der Code zum Secret passt (auch ±window Zeitschritte)."""
    return matching_step(secret, code, timestamp, window) is not None


def provisioning_uri(secret, account_name, issuer):
    """Inhalt des QR-Codes für Authenticator-Apps."""
    from urllib.parse import quote, urlencode

    label = quote(f"{issuer}:{account_name}", safe="")
    query = urlencode(
        {
            "secret": secret,
            "issuer": issuer,
            "algorithm": "SHA1",
            "digits": DIGITS,
            "period": PERIOD,
        }
    )
    return f"otpauth://totp/{label}?{query}"


def new_recovery_codes(count=RECOVERY_CODE_COUNT):
    return [
        "-".join(
            "".join(secrets.choice(ALPHABET) for _ in range(size))
            for size in RECOVERY_CODE_GROUPS
        )
        for _ in range(count)
    ]


def hash_recovery_code(code):
    """Einwegwert für die Datenbank.

    SHA-256 ohne Salz genügt hier: Die Codes haben 50 Bit Zufall, ein
    Wörterbuchangriff auf einen gestohlenen Hash ist damit aussichtslos - und
    anders als bei Passwörtern muss die Prüfung schnell bleiben, weil jeder
    Code einmal gegen alle gespeicherten Werte verglichen wird.
    """
    return hashlib.sha256(normalize(code).upper().encode("utf-8")).hexdigest()


def match_recovery_code(hashes, code):
    """Index des passenden Wiederherstellungscodes oder None."""
    if not hashes:
        return None
    candidate = hash_recovery_code(code)
    for index, stored in enumerate(hashes):
        if hmac.compare_digest(stored, candidate):
            return index
    return None
