from copy import deepcopy
from io import BytesIO
import json
import tempfile
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import uuid

from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image

from .models import Robot
from .serializers import EventSerializer
from .services.alert_service import AlertService
from .services import alert_satellite_service as maps
from .services import amap_event_location_service as addresses


class AmapEventMapTests(TestCase):
    def setUp(self):
        addresses._addresses.clear()
        self.point = {"latitude": 39.9616055, "longitude": 116.3520713, "coordinate_system": "WGS84",
                      "source": "cellular", "status": "valid", "accuracy_m": 104.499,
                      "sampled_at": timezone.now().timestamp()}
        self.address = {"status": "valid", "provider": "amap", "formatted_address": "北京市海淀区西土城路10号",
                        "road": "西土城路", "street_number": "10号", "units": [
                            {"name": "示例研究院", "distance_m": 90}], "queried_at": timezone.now().timestamp()}

    def test_conversion_matches_browser_and_original_wgs84_is_unchanged(self):
        original = deepcopy(self.point)
        longitude, latitude = addresses.display_coordinates(self.point, "amap")
        self.assertAlmostEqual(longitude, 116.35826532283059, places=7)
        self.assertAlmostEqual(latitude, 39.96296344257298, places=7)
        self.assertEqual(self.point, original)
        self.assertEqual(addresses.display_coordinates({"longitude": -73.98, "latitude": 40.75}, "amap"), (-73.98, 40.75))

    def test_complete_transparent_road_labels_are_composited_over_satellite_tiles(self):
        imagery = Image.new("RGBA", (256, 256), (20, 40, 60, 255))
        roads = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
        roads.putpixel((50, 50), (250, 220, 0, 255))
        with patch.object(maps, '_download_tile', side_effect=[imagery, roads]) as fetch:
            result = maps._fetch_tile(2, 1, 3, 'amap')
        self.assertEqual(result.getpixel((50, 50)), (250, 220, 0))
        self.assertEqual(result.getpixel((0, 0)), (20, 40, 60))
        urls = [urlsplit(call.args[0]) for call in fetch.call_args_list]
        self.assertEqual([url.netloc for url in urls], ['webst01.is.autonavi.com', 'wprd01.is.autonavi.com'])
        query = parse_qs(urls[1].query)
        self.assertEqual(query['style'], ['8'])
        self.assertEqual(query['lang'], ['zh_cn'])
        self.assertNotIn('ltype', query)

    def test_reverse_geocoding_uses_saved_coordinate_and_caches_without_exposing_credentials(self):
        body = {"status": "1", "regeocode": {"formatted_address": self.address['formatted_address'],
                "addressComponent": {"province": "北京市", "city": [], "streetNumber": {"street": "西土城路", "number": "10号"}},
                "pois": [{"id": "near", "name": "示例研究院", "distance": "90", "address": "西土城路10号"},
                         {"id": "far", "name": "远处单位", "distance": "900"}]}}
        response = BytesIO(('roamerx_event_address(' + json.dumps(body) + ');').encode())
        with patch.object(addresses.configuration, 'public_configuration', return_value={"amap": {"enabled": True, "key": "public-key"}}), \
             patch.object(addresses.configuration, 'security_code', return_value='private-secret'), \
             patch.object(addresses, '_open_address', return_value=response) as fetch:
            first = addresses.resolve_event_address(self.point)
            second = addresses.resolve_event_address(self.point)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(first, second)
        self.assertEqual(first['city'], '北京市')
        self.assertEqual(first['road'], '西土城路')
        self.assertEqual(first['units'][0]['name'], '示例研究院')
        self.assertEqual(len(first['units']), 1)
        self.assertNotIn('private-secret', json.dumps(first))
        self.assertEqual(first['longitude'], self.point['longitude'])
        query = parse_qs(urlsplit(fetch.call_args.args[0].full_url).query)
        self.assertEqual(query['location'], ['116.3582653,39.9629634'])
        self.assertEqual(query['jscode'], ['private-secret'])

    def test_amap_attachment_preserves_original_capture_and_camera_while_preferring_amap_address(self):
        robot = Robot.objects.create(code='AMAP-EVENT', name='Map event')
        when = timezone.now()
        context = {"captured_at": when.isoformat(), "geo_location": self.point,
                   "navigation_description": "事件巡检线", "location_description": "原始冻结位置说明"}
        payload = {"event_id": str(uuid.uuid4()), "event_type": "low_battery_alert", "severity": "high",
                   "occurred_at": when, "navigation_context": context, "source": {"code": "LOW_BATTERY_ALERT"}}
        event, _ = AlertService.ingest_edge_alert(robot, payload)
        event.snapshot_url = '/media/camera.jpg'
        event.save(update_fields=['snapshot_url'])
        original = deepcopy(event.raw_detection['navigation_context'])
        with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder), \
             patch.object(maps, 'preferred_provider', return_value='amap'), \
             patch.object(maps, 'resolve_event_address', return_value=self.address), \
             patch.object(maps, '_fetch_tile', return_value=Image.new('RGB', (256, 256), 'green')):
            self.assertEqual(maps.capture_pending_satellites(), 1)
            event.refresh_from_db()
            saved = event.raw_detection['navigation_context']
            self.assertEqual(saved['geo_location'], original['geo_location'])
            self.assertEqual(saved['location_description'], original['location_description'])
            self.assertEqual(event.snapshot_url, '/media/camera.jpg')
            state = saved['satellite_map']
            self.assertEqual(state['provider'], 'amap')
            self.assertEqual(state['mode'], 'hybrid')
            self.assertEqual(state['map_coordinate_system'], 'GCJ02')
            self.assertTrue(state['url'].endswith('-amap-hybrid-v1.png'))
            description = EventSerializer(event).data['location_description']
            self.assertIn('事件巡检线', description)
            self.assertIn('西土城路10号', description)
            self.assertIn('104.499', description)
            self.assertIn('高德逆地理编码', description)
            with Image.open(folder + '/alert-satellites/' + str(event.event_id) + '-amap-hybrid-v1.png') as image:
                self.assertEqual(image.size, (640, 384))
                self.assertEqual(image.getpixel((325, 149)), (224, 44, 54))

    def test_default_provider_requires_enabled_runtime_configuration_and_private_secret(self):
        with patch.object(addresses.configuration, 'configuration_status', return_value={"enabled": True, "key": "public", "security_code_configured": True}):
            self.assertEqual(addresses.preferred_provider(), 'amap')
        with patch.object(addresses.configuration, 'configuration_status', return_value={"enabled": False, "key": "public", "security_code_configured": True}):
            self.assertEqual(addresses.preferred_provider(), 'esri')

    def test_imu_estimate_keeps_its_cellular_anchor_accuracy_in_map_framing(self):
        estimate = {**self.point, 'source': 'cellular_imu', 'accuracy_m': None, 'anchor_accuracy_m': 104.499}
        self.assertEqual(maps.satellite_zoom(estimate, 'amap'), maps.satellite_zoom(self.point, 'amap'))
