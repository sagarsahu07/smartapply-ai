"""Print a new Fernet key for TOKEN_ENCRYPTION_KEY.

Run from the project root:
    python -m scripts.generate_key

Put the printed value in your .env file (never commit it, never share it). Losing the key means saved
Gmail connections can't be read and must be reconnected.
"""

from __future__ import annotations

from core.token_crypto import TokenCryptoError, generate_key


def main() -> int:
    try:
        print(generate_key())
    except ImportError:
        print("The 'cryptography' package is missing. Run: pip install -r requirements.txt")
        return 1
    except TokenCryptoError as exc:
        print(exc.user_message)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
