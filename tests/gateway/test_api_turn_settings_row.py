"""The API turn settings reader answers a missing row with no settings, never a damaged one with a crash.

A session's saved ``gateway.api.settings.v1.<session_id>`` row feeds every payload-less API turn
(``check_api_turn`` / ``prepare_api_execution``). Regression for #175636: a corrupt row leaked
``json.decoder.JSONDecodeError`` and a non-object row leaked ``AttributeError`` from
``check_api_settings``. A missing (or empty) row is still no settings; a damaged row cannot say
whether the session carries a room execution policy, so it is refused as ``storage_unavailable`` —
the answer ``session_ancillary.control_snapshot`` already gives a damaged goal/loop/heartbeat row.
"""
import pytest

from gateway.session_api_turn import admit_api_turn, api_settings, prepare_api_execution
from gateway.session_contract import SessionRef
from persistence.core.errors import AuthorityRefusal

SETTINGS_KEY = 'gateway.api.settings.v1.'


def _admitted_turn(api, session_id):
    _, ref, _ = admit_api_turn(api, session_id=session_id, user_message='hello', conversation_history=[])
    return ref


def test_a_missing_or_empty_settings_row_prepares_the_default_settings(api, owner):
    assert api_settings(owner, SessionRef('default', 'never-admitted')) == {}
    ref = _admitted_turn(api, 'empty-row')
    owner.persistence.state_meta.set(SETTINGS_KEY + ref.session_id, '')
    assert api_settings(owner, ref) == {}
    assert prepare_api_execution(owner, ref, {'text': 'follow-up'})['settings'] == {}


def test_a_saved_settings_object_still_prepares_the_follow_up(api, owner):
    ref = _admitted_turn(api, 'valid-row')
    saved = '{"session_history_delivery":"full"}'
    owner.persistence.state_meta.set(SETTINGS_KEY + ref.session_id, saved)
    assert api_settings(owner, ref) == {'session_history_delivery': 'full'}
    assert prepare_api_execution(owner, ref, {'text': 'follow-up'})['settings'] == {'session_history_delivery': 'full'}
    assert owner.persistence.state_meta.get(SETTINGS_KEY + ref.session_id) == saved


@pytest.mark.parametrize('name, damaged', [
    ('corrupt-object', '{bad'),
    ('json-list', '[1,2]'),
    ('json-null', 'null'),
    ('json-string', '"text"'),
    ('json-number', '7'),
])
def test_a_damaged_settings_row_is_refused_not_a_raw_decoder_error(api, owner, name, damaged):
    ref = _admitted_turn(api, name)
    owner.persistence.state_meta.set(SETTINGS_KEY + ref.session_id, damaged)
    with pytest.raises(AuthorityRefusal) as refused:
        prepare_api_execution(owner, ref, {'text': 'follow-up'})
    assert refused.value.reason == 'storage_unavailable'
    assert refused.value.field == 'api_settings'
    # The read never rewrites the row: the next admitted request carries its own settings.
    assert owner.persistence.state_meta.get(SETTINGS_KEY + ref.session_id) == damaged


def test_the_next_admitted_request_replaces_a_damaged_settings_row(api, owner):
    ref = _admitted_turn(api, 'heals')
    owner.persistence.state_meta.set(SETTINGS_KEY + ref.session_id, '{bad')
    _, _, row = admit_api_turn(api, session_id='heals', user_message='again', conversation_history=[])
    assert api_settings(owner, ref) == row['payload']['api_turn_v1']['settings']
