"""
Password hashing (Argon2id via pwdlib) and password policy.

- hash_password / verify_password are the only way passwords are handled.
- verify_password never raises on a malformed stored hash; it returns False.
- dummy_verify() spends the same time as a real check, so a login for an
  unknown e-mail is not measurably faster than one with a wrong password.
- Passwords are never logged and never leave this module except as hashes.
"""

from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError


_hasher = PasswordHash.recommended()  # Argon2id with pwdlib's recommended parameters
_dummy_hash: str | None = None

MIN_LENGTH = 12
MAX_LENGTH = 128

# A few of the most common passwords that meet the length rule. A real
# deployment should check a breached-password list (e.g. HIBP k-anonymity).
_COMMON = frozenset({
    "password1234", "123456789012", "qwertyuiopas", "passwordpassword",
    "iloveyou1234", "welcome12345", "admin1234567", "vyapaarsaathi",
    "qwerty123456", "letmein12345",
})


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password, password_hash)
    except UnknownHashError:
        return False


def verify_and_maybe_rehash(password: str, password_hash: str) -> tuple[bool, str | None]:
    """(valid, new_hash). new_hash is set when the stored hash uses outdated parameters."""
    try:
        return _hasher.verify_and_update(password, password_hash)
    except UnknownHashError:
        return False, None


def dummy_verify(password: str) -> None:
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = _hasher.hash("dummy-password-for-timing")
    _hasher.verify(password, _dummy_hash)


def password_problems(password: str, *, email: str | None = None, name: str | None = None) -> list[str]:
    """Reasons the password is unacceptable; empty if it is fine."""
    problems = []
    if len(password) < MIN_LENGTH:
        problems.append(f"must be at least {MIN_LENGTH} characters")
    if len(password) > MAX_LENGTH:
        problems.append(f"must be at most {MAX_LENGTH} characters")

    classes = sum((
        any(c.islower() for c in password),
        any(c.isupper() for c in password),
        any(c.isdigit() for c in password),
        any(not c.isalnum() for c in password),
    ))
    if classes < 3:
        problems.append("must mix at least three of: lowercase, uppercase, digits, symbols")
    if len(set(password)) < 5:
        problems.append("must not be mostly one repeated character")

    lowered = password.lower()
    if lowered in _COMMON:
        problems.append("is too common")
    personal = [email.split("@")[0] if email else None, *(name.split() if name else [])]
    if any(part and len(part) >= 4 and part.lower() in lowered for part in personal):
        problems.append("must not contain your name or e-mail")
    return problems
