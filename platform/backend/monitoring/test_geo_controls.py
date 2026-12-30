import gzip
import io
import os
from unittest.mock import patch
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from .models import RemoteCommand, Robot


class GeographicControlTests(TestCase):
    def setUp(self):
        self.robot = Robot.objects.create(code="GEO-CONTROL", name="Geo control")
        self.client = APIClient()
        self.url = f"/api/robots/{self.robot.pk}/geo-location/"
        self.user = get_user_model().objects.create_user(username="geo-control")

    def test_actions_require_authentication(self):
        self.assertIn(self.client.post(self.url, {"action": "reanchor"}).status_code, (401, 403))
        self.assertEqual(RemoteCommand.objects.count(), 0)

    def test_commands_are_queued_without_navigation_or_inline_external_requests(self):
        self.client.force_authenticate(self.user)
        for action, extra in [("align_heading", {"heading_deg": 90}), ("reanchor", {}), ("reset_imu", {})]:
            with self.subTest(action=action), patch("monitoring.geo_views._open_amap") as external:
                response = self.client.post(self.url, {"action": action, **extra}, format="json")
                self.assertEqual(response.status_code, 202, response.data)
                command = RemoteCommand.objects.get(pk=response.data["command"]["id"])
                self.assertEqual(command.command_type, "geo_location." + action)
                self.assertEqual(command.payload, extra)
                self.assertEqual(command.operator, self.user)
                self.assertIsNone(command.task_execution_id)
                self.assertAlmostEqual((command.expires_at - command.issued_at).total_seconds(), 120, delta=1)
                external.assert_not_called()

    def test_invalid_heading_or_action_does_not_queue_commands(self):
        self.client.force_authenticate(self.user)
        for value in [None, True, "90", -1, 360, "Infinity", "NaN"]:
            response = self.client.post(self.url, {"action": "align_heading", "heading_deg": value}, format="json")
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.post(self.url, {"action": "nav.start"}, format="json").status_code, 400)
        self.assertEqual(RemoteCommand.objects.count(), 0)


class AmapProxyTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.url = "/api/amap-service/v3/geocode/regeo?key=public-js-key&jscode=untrusted"

    @patch.dict(os.environ, {"AMAP_SECURITY_JS_CODE": "server-private-value"})
    def test_raster_proxy_uses_fixed_provider_styles_and_valid_tile_coordinates(self):
        for kind, host, style in [('satellite', 'webst01.is.autonavi.com', '6'),
                                  ('roadnet', 'wprd01.is.autonavi.com', '8'),
                                  ('roadnet-labels', 'wprd01.is.autonavi.com', '8')]:
            upstream = io.BytesIO(b'provider-image')
            upstream.headers = {'Content-Type': 'image/png'}
            with patch('monitoring.geo_views._open_amap', return_value=upstream) as fetch:
                response = self.client.get('/api/amap-service/raster/'+kind+'?x=2&y=1&z=3&style=9&ltype=11&url=untrusted',
                    HTTP_ORIGIN='http://testserver')
            self.assertEqual(response.status_code, 200)
            url = urlsplit(fetch.call_args.args[0].full_url)
            self.assertEqual(url.netloc, host)
            self.assertEqual(url.path, '/appmaptile')
            query = parse_qs(url.query)
            self.assertEqual(query['style'], [style])
            self.assertNotIn('url', query)
            self.assertNotIn('jscode', query)
            if kind == 'roadnet-labels':
                self.assertNotIn('ltype', query)
                self.assertEqual(query['lang'], ['zh_cn'])
            elif kind == 'roadnet':
                self.assertEqual(query['ltype'], ['11'])
        with patch('monitoring.geo_views._open_amap') as fetch:
            for query in ['', '?x=-1&y=1&z=3', '?x=8&y=1&z=3', '?x=1&y=1&z=21']:
                response = self.client.get('/api/amap-service/raster/satellite'+query, HTTP_ORIGIN='http://testserver')
                self.assertEqual(response.status_code, 400)
            fetch.assert_not_called()

    @patch.dict(os.environ, {"AMAP_SECURITY_JS_CODE": "server-private-value"})
    def test_gzip_map_style_is_decoded_before_forwarding_and_size_stays_bounded(self):
        payload = b'\x0a\x03map'
        for content, expected_status in [(payload, 200), (b'x' * (5 * 1024 * 1024 + 1), 502)]:
            upstream = io.BytesIO(gzip.compress(content))
            upstream.headers = {'Content-Type': 'application/x-protobuf', 'Content-Encoding': 'gzip'}
            with patch('monitoring.geo_views._open_amap', return_value=upstream):
                response = self.client.get('/api/amap-service/style/style/26/v1/pbf/default?key=public-js-key',
                    HTTP_ORIGIN='http://testserver')
            self.assertEqual(response.status_code, expected_status)
            if expected_status == 200:
                self.assertEqual(response.content, payload)
                self.assertEqual(response['Content-Type'], 'application/x-protobuf')
                self.assertNotIn('Content-Encoding', response)

    @patch.dict(os.environ, {"AMAP_SECURITY_JS_CODE": "server-private-value"})
    def test_sdk_and_new_renderer_services_use_fixed_upstreams(self):
        cases = [
            ('sdk/maps', 'webapi.amap.com', '/maps'),
            ('permissions/web/init', 'jsapi.amap.com', '/web/init'),
            ('tiles/combo', 'o1.amap.com', '/combo'),
            ('style/style/26/v1/pbf/default', 'o4.amap.com', '/style/26/v1/pbf/default'),
        ]
        for path, host, upstream_path in cases:
            with self.subTest(path=path):
                upstream = io.BytesIO(b'var SDK = 1;' if path.startswith('sdk/') else b'{}')
                upstream.headers = {'Content-Type': 'application/json'}
                with patch('monitoring.geo_views._open_amap', return_value=upstream) as fetch:
                    result = self.client.get('/api/amap-service/'+path+'?key=public-js-key', HTTP_ORIGIN='http://testserver')
                self.assertEqual(result.status_code, 200)
                request = fetch.call_args.args[0]
                self.assertEqual(urlsplit(request.full_url).netloc, host)
                self.assertEqual(urlsplit(request.full_url).path, upstream_path)
                query = parse_qs(urlsplit(request.full_url).query)
                if path.startswith('sdk/'):
                    self.assertNotIn('jscode', query)
                    self.assertIn('javascript', result['Content-Type'])
                else:
                    self.assertEqual(query['jscode'], ['server-private-value'])

    @patch.dict(os.environ, {"AMAP_SECURITY_JS_CODE": "server-private-value"})
    def test_renderer_post_forwards_only_read_only_tile_requests(self):
        upstream = io.BytesIO(b'{"tile_urls":[]}')
        upstream.headers = {'Content-Type': 'application/json'}
        with patch('monitoring.geo_views._open_amap', return_value=upstream) as fetch:
            response = self.client.post('/api/amap-service/permissions/web_map/get_tile?key=public-js-key',
                data='version=v1&pbf_version=v2', content_type='application/x-www-form-urlencoded', HTTP_ORIGIN='http://testserver')
        self.assertEqual(response.status_code, 200)
        request = fetch.call_args.args[0]
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(request.data, b'version=v1&pbf_version=v2')
        self.assertEqual(urlsplit(request.full_url).netloc, 'jsapi.amap.com')
        with patch('monitoring.geo_views._open_amap') as fetch:
            denied = self.client.post('/api/amap-service/permissions/account/delete', {}, HTTP_ORIGIN='http://testserver')
            self.assertEqual(denied.status_code, 404)
            self.assertEqual(self.client.get('/api/amap-service/style/style/../admin', HTTP_ORIGIN='http://testserver').status_code, 404)
            fetch.assert_not_called()

    @patch.dict(os.environ, {"AMAP_SECURITY_JS_CODE": "server-private-value"})
    def test_sdk_jsonp_is_executable_javascript_with_nosniff_enabled(self):
        upstream = io.BytesIO(b'jsonp_123_456_({"status":"1"})')
        upstream.headers = {"Content-Type": "application/json;charset=utf-8"}
        with patch("monitoring.geo_views._open_amap", return_value=upstream):
            response = self.client.get(self.url + '&callback=jsonp_123_456_', HTTP_ORIGIN='http://testserver')
        self.assertEqual(response['Content-Type'], 'application/javascript; charset=utf-8')
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')

    @patch.dict(os.environ, {"AMAP_SECURITY_JS_CODE": "server-private-value"})
    def test_non_jsonp_and_mismatched_callbacks_keep_json_content_type(self):
        for body, callback in [(b'{"status":"1"}', 'jsonp_123_456_'), (b'other({})', 'jsonp_123_456_'),
                               (b'alert(1)({})', 'alert(1)')]:
            upstream = io.BytesIO(body)
            upstream.headers = {"Content-Type": "application/json"}
            with patch("monitoring.geo_views._open_amap", return_value=upstream):
                response = self.client.get(self.url, {'callback': callback}, HTTP_ORIGIN='http://testserver')
            self.assertTrue(response['Content-Type'].startswith('application/json'))

    @patch.dict(os.environ, {"AMAP_SECURITY_JS_CODE": "server-private-value"})
    def test_same_origin_proxy_injects_secret_and_redacts_response(self):
        upstream = io.BytesIO(b'{"detail":"server-private-value"}')
        upstream.headers = {"Content-Type": "application/json"}
        with patch("monitoring.geo_views._open_amap", return_value=upstream) as fetch:
            response = self.client.get(self.url, HTTP_REFERER="http://testserver/dashboard/robots")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"server-private-value", response.content)
        self.assertEqual(response["Cache-Control"], "no-store")
        call = fetch.call_args
        url = urlsplit(call.args[0].full_url)
        self.assertEqual(url.netloc, "restapi.amap.com")
        self.assertEqual(parse_qs(url.query)["jscode"], ["server-private-value"])
        self.assertEqual(call.kwargs["timeout"], 8)

    def test_invalid_origin_path_and_missing_configuration_make_no_external_call(self):
        with patch("monitoring.geo_views._open_amap") as fetch:
            self.assertEqual(self.client.get(self.url).status_code, 403)
            self.assertEqual(self.client.get(self.url, HTTP_ORIGIN="https://unrelated.example").status_code, 403)
            self.assertEqual(self.client.get("/api/amap-service/v5/unsupported", HTTP_ORIGIN="http://testserver").status_code, 404)
            with patch.dict(os.environ, {"AMAP_SECURITY_JS_CODE": "", "AMAP_SECURITY_JS_CODE_FILE": "/nonexistent/amap.key"}):
                self.assertEqual(self.client.get(self.url, HTTP_ORIGIN="http://testserver").status_code, 503)
            fetch.assert_not_called()

    @patch.dict(os.environ, {"AMAP_SECURITY_JS_CODE": "server-private-value"})
    def test_upstream_error_never_exposes_credential_bearing_url(self):
        with patch("monitoring.geo_views._open_amap", side_effect=URLError("url?jscode=server-private-value")):
            response = self.client.get(self.url, HTTP_ORIGIN="http://testserver")
        self.assertEqual(response.status_code, 502)
        self.assertNotIn(b"server-private-value", response.content)

    def test_configuration_status_is_authenticated_and_never_returns_security_code(self):
        url = "/api/map-services/amap/"
        self.assertIn(self.client.get(url).status_code, (401, 403))
        self.client.force_authenticate(get_user_model().objects.create_user(username="amap-status"))
        with patch.dict(os.environ, {"AMAP_SECURITY_JS_CODE": "private-code"}):
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["security_code_configured"])
        self.assertNotIn("private-code", str(response.data))
