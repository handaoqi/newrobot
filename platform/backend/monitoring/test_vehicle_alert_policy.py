from uuid import uuid4
from unittest.mock import patch
from django.contrib.auth import get_user_model

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory

from .models import AlertSkillBinding, InspectionEvent, Robot, RobotCommand, SpeechTemplate
from .serializers import PersonDetectionIngestSerializer
from .services.alert_service import AlertService, is_bicycle_detection, vehicle_parking_class
from .views import queue_bicycle_departure_speech


class VehicleAlertPolicyTests(TestCase):
    def setUp(self):
        self.robot = Robot.objects.create(code='vehicle-test', name='vehicle-test', location='test')

    def detection(self, label='car', track='car-one', **extra):
        return dict(type='vehicle_illegal_parking', label='vehicle', object_class=label, track_id=track,
                    alert_instance_id=str(uuid4()), confirmed_frames=3, confirmation_window_seconds=3,
                    reminder_sequence=1, confidence=0.9, **extra)

    def ingest(self, detection, robot=None):
        return AlertService.ingest_telemetry_bicycle_detection(robot or self.robot, detection, location='test',
            reported_at=timezone.now(), camera_id='front', stream_id='stream', frame_width=1280, frame_height=720)

    def test_retries_are_idempotent_but_distinct_targets_and_reminders_are_not_merged(self):
        first = self.detection()
        event, created = self.ingest(first)
        self.assertTrue(created)
        same, created = self.ingest(first)
        self.assertFalse(created)
        self.assertEqual(same.pk, event.pk)
        second, created = self.ingest(self.detection('truck', 'truck-two'))
        self.assertTrue(created)
        self.assertNotEqual(second.pk, event.pk)
        reminder = self.detection()
        reminder['reminder_sequence'] = 2
        third, created = self.ingest(reminder)
        self.assertTrue(created)
        self.assertEqual(InspectionEvent.objects.count(), 3)
        self.assertEqual(third.raw_detection['reminder_sequence'], 2)
        self.robot.refresh_from_db()
        self.assertEqual(self.robot.today_alerts, 3)

    def test_explicit_nonvehicles_never_fall_back_from_legacy_vehicle_event_title(self):
        for label in ('person', 'dog', 'animal', 'unknown', 'bus'):
            self.assertFalse(is_bicycle_detection(self.detection(label)))
            self.assertEqual(vehicle_parking_class(self.detection(label)), '')
        for label in ('bicycle', 'motorcycle', 'car', 'truck'):
            self.assertTrue(is_bicycle_detection(self.detection(label)))
            event, _ = self.ingest(self.detection(label))
            self.assertNotIn('违停', event.title)

    def test_instance_uuid_is_scoped_to_robot(self):
        payload = self.detection()
        first, _ = self.ingest(payload)
        other = Robot.objects.create(code='other-vehicle', name='other')
        second, created = self.ingest(payload, other)
        self.assertTrue(created)
        self.assertNotEqual(first.event_id, second.event_id)

    @override_settings(BICYCLE_AUTO_SPEECH_ENABLED=True, BICYCLE_AUTO_SPEECH_COOLDOWN_SECONDS=10)
    @patch('monitoring.views.tts_service.synthesize_speech', return_value=('tts-audio/test.mp3', True))
    def test_each_new_instance_gets_one_voice_command_without_robot_global_cooldown(self, synthesize):
        template = SpeechTemplate.objects.create(name='vehicle template', text='vehicle reminder')
        AlertSkillBinding.objects.update_or_create(skill_key='bicycle_alert', defaults={'template': template, 'enabled': True})
        request = APIRequestFactory().post('/')
        for label in ('bicycle', 'truck'):
            detection = self.detection(label, track=label)
            event, _ = self.ingest(detection)
            self.assertIsNotNone(queue_bicycle_departure_speech(request, self.robot, detection, event))
            self.assertIsNone(queue_bicycle_departure_speech(request, self.robot, detection, event))
        self.assertEqual(RobotCommand.objects.count(), 2)
        self.assertEqual(synthesize.call_count, 2)
        self.assertTrue(all(command.payload['dual_output'] for command in RobotCommand.objects.all()))

    def test_realtime_ingest_retains_six_categories_and_animal_species(self):
        payload = [{'track_id': str(i), 'label': label, 'confidence': 0.9,
                    'bbox': {'x': 1, 'y': 1, 'width': 60, 'height': 60}}
                   for i, label in enumerate(('bicycle', 'motorcycle', 'car', 'truck', 'person', 'dog'))]
        cleaned = PersonDetectionIngestSerializer().validate_detections(payload)
        self.assertEqual(len(cleaned), 6)
        self.assertEqual(cleaned[-1]['label'], 'dog')
        self.assertEqual(cleaned[-1]['category'], 'animal')

    @override_settings(BICYCLE_AUTO_SPEECH_ENABLED=True)
    @patch('monitoring.views.tts_service.synthesize_speech', return_value=('tts-audio/test.mp3', True))
    def test_http_retry_after_voice_failure_recovers_without_duplicate_event(self, synthesize):
        template = SpeechTemplate.objects.create(name='retry vehicle', text='vehicle reminder')
        AlertSkillBinding.objects.update_or_create(skill_key='bicycle_alert', defaults={'template': template, 'enabled': True})
        client = APIClient()
        client.force_authenticate(get_user_model().objects.create_user(username='vehicle-operator'))
        detection = self.detection('truck')
        payload = dict(sequence_id=str(uuid4()), robot_code=self.robot.code, reported_at=timezone.now().isoformat(),
            position={'name': 'test'}, motion={'speed': 0}, power={'battery_level': 80, 'charging': False},
            network={'signal_strength': 80}, runtime={'mode': 'auto', 'status': 'online'},
            video={'camera_id': 'front'}, detections=[detection])
        synthesize.side_effect = RuntimeError('temporary TTS failure')
        # The failed response leaves the instance durable; the outbox uses a fresh telemetry sequence on retry.
        with self.assertRaises(RuntimeError):
            client.post('/api/telemetry/ingest/', payload, format='json')
        self.assertEqual(InspectionEvent.objects.filter(robot=self.robot).count(), 1)
        synthesize.side_effect = None
        payload['sequence_id'] = str(uuid4())
        response = client.post('/api/telemetry/ingest/', payload, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(InspectionEvent.objects.filter(robot=self.robot).count(), 1)
        self.assertEqual(RobotCommand.objects.filter(robot=self.robot, payload__source='vision_bicycle_auto').count(), 1)
        payload['sequence_id'] = str(uuid4())
        response = client.post('/api/telemetry/ingest/', payload, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(RobotCommand.objects.filter(robot=self.robot, payload__source='vision_bicycle_auto').count(), 1)
