import pytest
from cryptography.fernet import Fernet, InvalidToken

from app.crypto import decrypt_str, encrypt_str, hash_phone, normalize_phone


def test_round_trip_and_random_iv():
    a, b = encrypt_str("Kavya, 9876543210"), encrypt_str("Kavya, 9876543210")
    assert a != b
    assert decrypt_str(a) == decrypt_str(b) == "Kavya, 9876543210"
    assert "9876543210" not in a


def test_normalize_phone():
    assert normalize_phone("+91 98765-43210") == normalize_phone("09876543210") == "9876543210"
    assert normalize_phone("919876543210") == "9876543210"


def test_hash_stable_and_pepper_dependent():
    h = hash_phone("+91 98765 43210", pepper="p1")
    assert h == hash_phone("09876543210", pepper="p1")
    assert h != hash_phone("9876543210", pepper="p2")
    assert "9876543210" not in h and len(h) == 64


def test_wrong_key_raises():
    k1, k2 = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    token = encrypt_str("secret", keys=k1)
    with pytest.raises(InvalidToken):
        decrypt_str(token, keys=k2)
    # Rotation: new key first, old key still decrypts.
    assert decrypt_str(token, keys=f"{k2},{k1}") == "secret"
