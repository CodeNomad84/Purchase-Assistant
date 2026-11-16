"""Password policy and hashing primitives shared by the API and the CLI.

The policy is deliberately checked in ONE place and reused by every schema that accepts a password
(platform provisioning, administrator resets, token redemption), so a new endpoint cannot quietly
ship a weaker rule. Hashing is bcrypt: Dex compares the stored hash with
``bcrypt.CompareHashAndPassword`` for the bundled identity provider.

A bcrypt hash covers at most 72 bytes. Rather than silently truncating longer passphrases (which
would make two different passwords interchangeable) the policy rejects them with an explicit error.
"""

from __future__ import annotations

import secrets
import string

import bcrypt

MIN_LENGTH = 8
MAX_LENGTH = 72  # characters; the byte-length limit below is stricter for non-ASCII
MAX_BYTES = 72
BCRYPT_ROUNDS = 12

LOWER = frozenset(string.ascii_lowercase)
UPPER = frozenset(string.ascii_uppercase)
DIGITS = frozenset(string.digits)
SPECIAL = frozenset(string.punctuation)
AMBIGUOUS = frozenset("O0Il1|`'\"{}[]()/\\")

#: Human-readable policy summary; kept in sync with ``frontend/src/lib/password.ts``.
POLICY_DESCRIPTION = (
    "at least 8 characters, including one uppercase letter, one lowercase letter, "
    "one digit and one special character"
)


def password_issues(value: str) -> list[str]:
    """Return the policy failures for ``value`` (empty list means the password is acceptable)."""

    issues: list[str] = []
    if len(value) < MIN_LENGTH:
        issues.append(f"Password must be at least {MIN_LENGTH} characters")
    if len(value) > MAX_LENGTH or len(value.encode("utf-8")) > MAX_BYTES:
        issues.append(f"Password must be at most {MAX_BYTES} bytes")
    if not any(char in UPPER for char in value):
        issues.append("Password must contain an uppercase letter")
    if not any(char in LOWER for char in value):
        issues.append("Password must contain a lowercase letter")
    if not any(char in DIGITS for char in value):
        issues.append("Password must contain a digit")
    if not any(char in SPECIAL for char in value):
        issues.append("Password must contain a special character")
    if any(char.isspace() for char in value):
        issues.append("Password must not contain whitespace")
    return issues


def validate_password_policy(value: str) -> str:
    """Pydantic-compatible validator: returns the password or raises ``ValueError``."""

    issues = password_issues(value)
    if issues:
        raise ValueError(issues[0])
    return value


def hash_password(plain: str) -> bytes:
    """bcrypt hash suitable for Dex's ``password.hash`` column (bytea)."""

    issues = password_issues(plain)
    if issues:  # defence in depth: never hash a value that bypassed the schema
        raise ValueError(issues[0])
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt(rounds=BCRYPT_ROUNDS))


def verify_password(plain: str, hashed: bytes) -> bool:
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed)
    except (ValueError, TypeError):  # malformed/oversized input is simply a failed check
        return False


def _pick(alphabet: str) -> str:
    return secrets.choice(alphabet)


def generate_temporary_password(length: int = 20) -> str:
    """Cryptographically random password that always satisfies the policy.

    Ambiguous glyphs are excluded because temporary passwords are read from a screen and typed by
    a human. The four required classes are seeded first and the result is shuffled with
    ``secrets.SystemRandom`` so the mandatory characters are not positionally predictable.
    """

    if length < 12:
        raise ValueError("temporary passwords must be at least 12 characters")
    safe_special = "".join(sorted(SPECIAL - AMBIGUOUS))
    safe_letters = "".join(sorted((LOWER | UPPER) - AMBIGUOUS))
    safe_digits = "".join(sorted(DIGITS - AMBIGUOUS))
    pool = safe_letters + safe_digits + safe_special
    chars = [
        _pick("".join(sorted(UPPER - AMBIGUOUS))),
        _pick("".join(sorted(LOWER - AMBIGUOUS))),
        _pick(safe_digits),
        _pick(safe_special),
    ]
    chars.extend(_pick(pool) for _ in range(length - len(chars)))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)
