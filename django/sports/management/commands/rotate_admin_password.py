"""
Management command & utility functions to rotate an administrator's password
(default: 'joe') to a cryptographically generated high-entropy secret (>220 bits),
revoke stale sessions, and clear any active brute-force/DDoS lockout records.

Usage:
    python manage.py rotate_admin_password --username joe
    python manage.py rotate_admin_password --username joe --length 40
    printf '%s' "$NEW_PW" | python manage.py rotate_admin_password --username joe --stdin --quiet-secret
"""
import math
import secrets
import sys

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import identify_hasher
from django.contrib.auth.password_validation import validate_password
from django.contrib.sessions.models import Session
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from sports.models import UserProfile

UPPER_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ"
LOWER_CHARS = "abcdefghijkmnopqrstuvwxyz"
DIGIT_CHARS = "23456789"
SYMBOL_CHARS = "!@#%^&*-_=+[]{}:,.?"
HIGH_ENTROPY_ALPHABET = UPPER_CHARS + LOWER_CHARS + DIGIT_CHARS + SYMBOL_CHARS
DEFAULT_PASSWORD_LENGTH = 36
MIN_HIGH_ENTROPY_LENGTH = 24


def calculate_entropy_bits(password: str) -> float:
    """Estimates pool-based cryptographic entropy bits of a password."""
    if not password:
        return 0.0
    pool = 0
    if any(c.isupper() for c in password):
        pool += 26
    if any(c.islower() for c in password):
        pool += 26
    if any(c.isdigit() for c in password):
        pool += 10
    if any(not c.isalnum() for c in password):
        pool += 20
    if pool <= 1:
        return 0.0
    return round(len(password) * math.log2(pool), 1)


def generate_high_entropy_password(length: int = DEFAULT_PASSWORD_LENGTH, user=None) -> str:
    """
    Generates a cryptographically random high-entropy password (>=24 chars, default 36 chars,
    ~225 bits of entropy) using secrets.SystemRandom and shell-safe unambiguous symbols.
    """
    target_len = max(MIN_HIGH_ENTROPY_LENGTH, int(length or DEFAULT_PASSWORD_LENGTH))
    rng = secrets.SystemRandom()

    for _ in range(25):
        chars = [
            *(secrets.choice(UPPER_CHARS) for _ in range(4)),
            *(secrets.choice(LOWER_CHARS) for _ in range(4)),
            *(secrets.choice(DIGIT_CHARS) for _ in range(4)),
            *(secrets.choice(SYMBOL_CHARS) for _ in range(4)),
        ]
        remaining = target_len - len(chars)
        chars.extend(secrets.choice(HIGH_ENTROPY_ALPHABET) for _ in range(remaining))
        rng.shuffle(chars)
        candidate = "".join(chars)
        try:
            validate_password(candidate, user=user)
            return candidate
        except ValidationError:
            continue

    # Fallback URL-safe 256-bit token + multi-class suffix
    fallback = f"{secrets.token_urlsafe(32)}!9Az"
    validate_password(fallback, user=user)
    return fallback


def _purge_user_sessions(user_pk, keep_session_key: str | None = None) -> int:
    revoked = 0
    try:
        for sess in Session.objects.filter(expire_date__gt=timezone.now()):
            if keep_session_key and sess.session_key == keep_session_key:
                continue
            try:
                decoded = sess.get_decoded()
            except Exception:
                continue
            if str(decoded.get("_auth_user_id")) == str(user_pk):
                sess.delete()
                revoked += 1
    except Exception:
        pass
    return revoked


def clear_account_lockouts(username: str) -> int:
    """Clears django-axes and sports_login_guard lockouts targeting `username`."""
    norm = (username or "").strip().lower()
    if not norm:
        return 0
    cleared = 0
    try:
        from axes.models import AccessAttempt
        deleted_axes, _ = AccessAttempt.objects.filter(username__iexact=norm).delete()
        cleared += int(deleted_axes or 0)
    except Exception:
        pass

    try:
        with connection.cursor() as cur:
            cur.execute(
                "DELETE FROM sports_login_guard WHERE LOWER(distinct_usernames) LIKE %s",
                [f"%{norm}%"],
            )
            if cur.rowcount and cur.rowcount > 0:
                cleared += int(cur.rowcount)
    except Exception:
        pass

    try:
        from sports.middleware import clear_ddos_username_throttle
        clear_ddos_username_throttle(norm)
    except Exception:
        pass

    return cleared


def apply_encoded_password_hash(
    username: str,
    encoded_hash: str,
    ensure_admin: bool = True,
    keep_session_key: str | None = None,
    revoke_sessions: bool = True,
    clear_lockouts: bool = True,
) -> dict:
    """
    Applies an already-hashed Django password string (e.g. pbkdf2_sha256$...) to `username`
    so multi-node sync (Lightsail <-> Mac Studio) never transmits plaintext credentials.
    """
    if not encoded_hash or "$" not in encoded_hash:
        raise ValueError("Invalid Django password hash format.")
    # Verify Django recognizes the hasher algorithm
    identify_hasher(encoded_hash)

    User = get_user_model()
    user = User.objects.filter(username__iexact=username).first()
    if not user:
        raise LookupError(f"User '{username}' does not exist.")

    user.password = encoded_hash
    update_fields = ["password"]
    if ensure_admin:
        user.is_active = True
        user.is_staff = True
        user.is_superuser = True
        update_fields.extend(["is_active", "is_staff", "is_superuser"])
    user.save(update_fields=update_fields)

    if ensure_admin:
        UserProfile.objects.update_or_create(user=user, defaults={"role": "ADMIN"})

    revoked = _purge_user_sessions(user.pk, keep_session_key=keep_session_key) if revoke_sessions else 0
    cleared = clear_account_lockouts(user.username) if clear_lockouts else 0
    return {
        "username": user.username,
        "revoked_sessions": revoked,
        "cleared_lockouts": cleared,
    }


def rotate_user_password(
    username: str = "joe",
    raw_password: str | None = None,
    length: int = DEFAULT_PASSWORD_LENGTH,
    ensure_admin: bool = True,
    create_if_missing: bool = False,
    keep_session_key: str | None = None,
    revoke_sessions: bool = True,
    clear_lockouts: bool = True,
) -> dict:
    """
    Rotates `username`'s password to a high-entropy secret, optionally revoking
    active sessions and clearing lockout records.
    """
    clean_uname = (username or "").strip()
    if not clean_uname:
        raise ValueError("Username cannot be empty.")

    User = get_user_model()
    user = User.objects.filter(username__iexact=clean_uname).first()
    created = False
    if not user:
        if not create_if_missing:
            raise LookupError(f"User '{clean_uname}' not found in auth_user.")
        user = User(
            username=clean_uname,
            is_active=True,
            is_staff=bool(ensure_admin),
            is_superuser=bool(ensure_admin),
        )
        created = True

    if raw_password is not None:
        candidate = raw_password.strip("\r\n")
        if len(candidate) < MIN_HIGH_ENTROPY_LENGTH:
            raise ValueError(
                f"Provided password must be at least {MIN_HIGH_ENTROPY_LENGTH} characters for high-entropy protection."
            )
        validate_password(candidate, user=user)
        entropy_bits = calculate_entropy_bits(candidate)
        if entropy_bits < 120.0:
            raise ValueError(
                f"Provided password entropy ({entropy_bits} bits) is below the 120-bit minimum."
            )
    else:
        candidate = generate_high_entropy_password(length=length, user=user)
        entropy_bits = calculate_entropy_bits(candidate)

    user.set_password(candidate)
    if ensure_admin:
        user.is_active = True
        user.is_staff = True
        user.is_superuser = True

    if created:
        user.save()
    else:
        update_fields = ["password"]
        if ensure_admin:
            update_fields.extend(["is_active", "is_staff", "is_superuser"])
        user.save(update_fields=update_fields)

    if ensure_admin:
        UserProfile.objects.update_or_create(user=user, defaults={"role": "ADMIN"})

    revoked = _purge_user_sessions(user.pk, keep_session_key=keep_session_key) if revoke_sessions else 0
    cleared = clear_account_lockouts(user.username) if clear_lockouts else 0

    return {
        "username": user.username,
        "created": created,
        "password": candidate,
        "encoded_hash": user.password,
        "length": len(candidate),
        "entropy_bits": entropy_bits,
        "revoked_sessions": revoked,
        "cleared_lockouts": cleared,
    }


class Command(BaseCommand):
    help = (
        "Rotate an admin user's password (default: joe) to a cryptographically random "
        "high-entropy password (>220 bits), revoke stale sessions, and clear lockouts."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--username",
            default="joe",
            help="Target username to rotate (case-insensitive, default: joe).",
        )
        parser.add_argument(
            "--length",
            type=int,
            default=DEFAULT_PASSWORD_LENGTH,
            help=f"Generated password length (min {MIN_HIGH_ENTROPY_LENGTH}, default {DEFAULT_PASSWORD_LENGTH}).",
        )
        parser.add_argument(
            "--stdin",
            action="store_true",
            help="Read the new high-entropy password from stdin instead of generating one.",
        )
        parser.add_argument(
            "--apply-hash-stdin",
            action="store_true",
            help="Read an already-encoded Django PBKDF2/Argon2 password hash from stdin and apply it directly.",
        )
        parser.add_argument(
            "--create-if-missing",
            action="store_true",
            help="Create the admin user if it does not exist yet.",
        )
        parser.add_argument(
            "--no-ensure-admin",
            action="store_true",
            help="Do not force is_staff/is_superuser/ADMIN profile flags on the target user.",
        )
        parser.add_argument(
            "--keep-sessions",
            action="store_true",
            help="Do not revoke existing active sessions for the target user.",
        )
        parser.add_argument(
            "--quiet-secret",
            action="store_true",
            help="Do not print the new plaintext password to stdout (useful on remote SSH stdin sync).",
        )

    def handle(self, *args, **options):
        username = options["username"]
        ensure_admin = not options["no_ensure_admin"]
        revoke_sessions = not options["keep_sessions"]

        if options["apply_hash_stdin"]:
            encoded = sys.stdin.read().strip()
            try:
                res = apply_encoded_password_hash(
                    username=username,
                    encoded_hash=encoded,
                    ensure_admin=ensure_admin,
                    revoke_sessions=revoke_sessions,
                    clear_lockouts=True,
                )
            except (ValueError, LookupError) as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write(
                self.style.SUCCESS(
                    f"Synced password hash for '{res['username']}' "
                    f"(revoked_sessions={res['revoked_sessions']}, cleared_lockouts={res['cleared_lockouts']})."
                )
            )
            return

        raw_pw = None
        if options["stdin"]:
            raw_pw = sys.stdin.read().strip("\r\n")
            if not raw_pw:
                raise CommandError("Expected password on stdin (--stdin), but stdin was empty.")

        try:
            result = rotate_user_password(
                username=username,
                raw_password=raw_pw,
                length=options["length"],
                ensure_admin=ensure_admin,
                create_if_missing=options["create_if_missing"],
                revoke_sessions=revoke_sessions,
                clear_lockouts=True,
            )
        except (ValueError, LookupError, ValidationError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            self.style.SUCCESS(
                f"Rotated password for admin '{result['username']}' "
                f"(len={result['length']}, ~{result['entropy_bits']} bits entropy, "
                f"revoked_sessions={result['revoked_sessions']}, cleared_lockouts={result['cleared_lockouts']})."
            )
        )
        if not options["quiet_secret"]:
            self.stdout.write(f"NEW_PASSWORD={result['password']}")
