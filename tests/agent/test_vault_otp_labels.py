"""The OTP classifier reads the code field's wording in the vault prompt's other languages (#178160).

``classify_otp_controls`` only knew English phrases with the qualifier before the word "code", so a
French or Spanish sign-in page whose code field is labelled (and carries no ``autocomplete``) was
answered ``no_code_field`` and the masked code prompt never opened. ``_normalize_text`` also split a
word at its accent ("vérification" -> "ve rification"), so no accented label could ever match.
"""
import pytest

from agent.vault_login_classifier import LoginControl, classify_otp_controls


def _is_code_field(label, name="code"):
    control = LoginControl(autocomplete="", form_index=0, index=0, label=label, name=name,
                           type="text", max_length=6)
    return bool(classify_otp_controls([control]))


@pytest.mark.parametrize("label", [
    "Verification code",
    "Code de vérification",
    "Code reçu",
    "Saisissez le code à 6 chiffres",
    "Código de verificación",
    "Código de seguridad",
    "6-digit code",
])
def test_a_localised_second_factor_label_is_classified(label):
    assert _is_code_field(label)


@pytest.mark.parametrize("label, name", [
    ("Postal code", ""),
    ("Code postal", ""),
    ("Code postal (5 chiffres)", "postal"),
    ("Promo code", ""),
    ("Zip code", ""),
    ("Gift card code", ""),
])
def test_a_code_word_that_is_not_a_second_factor_stays_out(label, name):
    assert not _is_code_field(label, name)
