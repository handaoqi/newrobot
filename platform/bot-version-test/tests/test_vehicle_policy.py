from bike_bot.alert_policy import VehicleAlertPolicy


def test_three_distinct_nonconsecutive_frames_within_three_seconds():
    policy = VehicleAlertPolicy()
    assert policy.observe('car', 1, 0) is None
    assert policy.observe('car', 3, 1.5) is None
    result = policy.observe('car', 6, 3)
    assert result['confirmed_frames'] == 3
    assert result['reminder_sequence'] == 1


def test_old_duplicate_and_out_of_order_frames_do_not_count():
    policy = VehicleAlertPolicy()
    assert policy.observe('car', 1, 0) is None
    assert policy.observe('car', 1, 0.2) is None
    assert policy.observe('car', 0, 0.3) is None
    assert policy.observe('car', 2, 3.01) is None
    assert policy.observe('car', 3, 3.5) is None
    assert policy.observe('car', 4, 4)['confirmed_frames'] == 3


def test_tracks_cannot_contribute_to_each_others_confirmation():
    policy = VehicleAlertPolicy()
    assert policy.observe('one', 1, 0) is None
    assert policy.observe('two', 2, 0.5) is None
    assert policy.observe('three', 3, 1) is None


def test_each_vehicle_has_its_own_repeat_deadline_and_fresh_evidence():
    policy = VehicleAlertPolicy()
    first = None
    for frame, at in enumerate((0, 0.5, 1)):
        first = policy.observe('one', frame, at)
    for frame, at in enumerate((1.5, 2, 2.5)):
        result = policy.observe('two', frame, at)
    assert result is not None
    assert policy.observe('one', 4, 299.5) is None
    assert policy.observe('one', 5, 300.5) is None
    repeat = policy.observe('one', 6, 301)
    assert repeat['reminder_sequence'] == 2
    assert repeat['alert_instance_id'] != first['alert_instance_id']


def test_expired_target_and_failed_enqueue_can_be_confirmed_again():
    policy = VehicleAlertPolicy()
    for i in range(3):
        result = policy.observe('one', i, i * 0.5)
    assert result
    policy.retry_enqueue('one')
    assert policy.observe('one', 3, 1.5)['reminder_sequence'] == 1
    policy.expire(32)
    assert 'one' not in policy.targets
